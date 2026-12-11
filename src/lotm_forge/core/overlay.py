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
import shutil
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, Self

from lotm.big import BigArchiveError, BigOverlay, BigOverlayEntry

from .errors import (
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveValidationError,
    OperationCancelledError,
    raise_translated_archive_error,
)
from .paths import resolve_path, validate_extract_target
from .session import (
    ArchiveEntryInfo,
    ArchiveSessionProtocol,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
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
        self._mounted_archives = tuple(
            resolve_path(path) for path in overlay.mounted_archives
        )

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
        except BigArchiveError as exc:
            detail = str(exc)
            if type(exc) is BigArchiveError and "not found" in detail.lower():
                raise ArchiveNotFoundError(
                    f"Archive entry '{entry_name}' was not found in '{self._label}'.",
                    detail,
                ) from exc
            raise_translated_archive_error(exc, f"resolve '{entry_name}'")
        except Exception as exc:
            raise_translated_archive_error(exc, f"resolve '{entry_name}'")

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

        if entry.size <= max_bytes:
            try:
                data = overlay.read_entry(entry.name)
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
            overlay.stream_entry(entry.name, on_chunk)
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
        """
        overlay = self._require_overlay()
        dest_dir = Path(output_dir)
        if dest_dir.exists() and not dest_dir.is_dir():
            raise ArchiveValidationError(
                f"Extraction destination is not a directory: '{dest_dir}'.",
            )

        try:
            native_entries = overlay.get_entries(filter_pattern)
        except Exception as exc:
            raise_translated_archive_error(
                exc,
                f"check overwrites for '{self._label}'",
            )

        dest_exists = dest_dir.exists()
        conflicts: list[OverwriteEntryInfo] = []
        for entry in native_entries:
            target = validate_extract_target(dest_dir, entry.name)
            if not dest_exists or not target.exists():
                continue
            is_dir = target.is_dir()
            existing_size = 0
            if not is_dir:
                try:
                    existing_size = target.stat().st_size
                except OSError as exc:
                    raise ArchiveIOError(
                        f"Could not inspect existing file '{target}'.",
                        str(exc),
                    ) from exc
            conflicts.append(
                OverwriteEntryInfo(
                    name=entry.name,
                    size=entry.size,
                    offset=entry.offset,
                    target_path=target,
                    existing_size=existing_size,
                    is_directory=is_dir,
                ),
            )
        return conflicts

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
        """
        overlay = self._require_overlay()
        dest_dir = Path(output_dir)
        if dest_dir.exists():
            if not dest_dir.is_dir():
                raise ArchiveValidationError(
                    f"Extraction destination is not a directory: '{dest_dir}'.",
                )
        elif create_directories:
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ArchiveIOError(
                    f"Could not create extraction directory '{dest_dir}'.",
                    str(exc),
                ) from exc
        else:
            raise ArchiveNotFoundError(
                f"Extraction directory does not exist: '{dest_dir}'.",
            )

        try:
            native_entries = overlay.get_entries(filter_pattern)
        except Exception as exc:
            raise_translated_archive_error(exc, f"extract '{self._label}'")

        dest_root = resolve_path(dest_dir)
        planned: list[tuple[BigOverlayEntry, Path, Path]] = []
        for entry in native_entries:
            target = validate_extract_target(dest_root, entry.name)
            if target.is_dir():
                raise ArchiveIOError(
                    f"Cannot overwrite existing directory '{target}' with file "
                    f"'{entry.name}'.",
                    str(target),
                )
            rel_path = target.relative_to(dest_root)
            planned.append((entry, target, rel_path))

        if not planned:
            return

        total_archive_size = sum(entry.size for entry, _t, _r in planned)
        if safe_mode:
            self._extract_safe_mode(
                overlay,
                dest_root,
                planned,
                total_archive_size=total_archive_size,
                progress_callback=progress_callback,
            )
            return

        self._extract_direct(
            overlay,
            planned,
            total_archive_size=total_archive_size,
            progress_callback=progress_callback,
        )

    def _stream_into_file(
        self,
        overlay: BigOverlay,
        entry: BigOverlayEntry,
        target_path: Path,
        *,
        total_transferred_before: int,
        total_archive_size: int,
        progress_callback: ProgressCallback | None,
    ) -> int:
        """Stream a single overlay entry atomically into `target_path`."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        was_cancelled = False
        progress_emitted = False
        temp_path: Path | None = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=target_path.parent,
                prefix=f".{target_path.name}.",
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
                            total_bytes_transferred=total_transferred_before + written,
                            total_archive_size=total_archive_size,
                        )
                        if not progress_callback(info):
                            was_cancelled = True
                            return False
                    return True

                overlay.stream_entry(entry.name, on_chunk)
                if was_cancelled:
                    raise OperationCancelledError(
                        f"Cancelled extracting '{self._label}'.",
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
                        total_bytes_transferred=total_transferred_before,
                        total_archive_size=total_archive_size,
                    )
                    if not progress_callback(info):
                        was_cancelled = True
                        raise OperationCancelledError(
                            f"Cancelled extracting '{self._label}'.",
                        )
                tmp_file.flush()
            os.replace(temp_path, target_path)
            temp_path = None
        except Exception as exc:
            if temp_path is not None:
                with contextlib.suppress(OSError):
                    temp_path.unlink(missing_ok=True)
            raise_translated_archive_error(
                exc,
                f"extract '{self._label}'",
                was_cancelled=was_cancelled,
            )

        return total_transferred_before + written

    def _extract_direct(
        self,
        overlay: BigOverlay,
        planned: list[tuple[BigOverlayEntry, Path, Path]],
        *,
        total_archive_size: int,
        progress_callback: ProgressCallback | None,
    ) -> None:
        """Extract winning overlay entries directly into their final paths."""
        total_transferred = 0
        for entry, target, _rel_path in planned:
            total_transferred = self._stream_into_file(
                overlay,
                entry,
                target,
                total_transferred_before=total_transferred,
                total_archive_size=total_archive_size,
                progress_callback=progress_callback,
            )

    def _extract_safe_mode(
        self,
        overlay: BigOverlay,
        dest_root: Path,
        planned: list[tuple[BigOverlayEntry, Path, Path]],
        *,
        total_archive_size: int,
        progress_callback: ProgressCallback | None,
    ) -> None:
        """Stage entries in a hidden temp folder and commit with rollback on failure."""
        token = uuid.uuid4().hex
        stage_dir = dest_root / f".lotm-forge-stage-{token}"
        backup_dir = dest_root / f".lotm-forge-backup-{token}"
        staged_pairs: list[tuple[Path, Path, Path]] = []
        committed_new: list[Path] = []
        backed_up: list[tuple[Path, Path]] = []

        try:
            stage_dir.mkdir(parents=True, exist_ok=True)
            total_transferred = 0
            for entry, target, rel_path in planned:
                staged_file = stage_dir / rel_path
                total_transferred = self._stream_into_file(
                    overlay,
                    entry,
                    staged_file,
                    total_transferred_before=total_transferred,
                    total_archive_size=total_archive_size,
                    progress_callback=progress_callback,
                )
                staged_pairs.append((staged_file, target, rel_path))

            for staged_file, target, rel_path in staged_pairs:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    backup_file = backup_dir / rel_path
                    backup_file.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(target, backup_file)
                    backed_up.append((backup_file, target))
                else:
                    committed_new.append(target)
                os.replace(staged_file, target)
        except Exception as exc:
            for created in reversed(committed_new):
                with contextlib.suppress(OSError):
                    created.unlink(missing_ok=True)
            for backup_file, original in reversed(backed_up):
                with contextlib.suppress(OSError):
                    os.replace(backup_file, original)
            raise_translated_archive_error(exc, f"extract '{self._label}'")
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
            shutil.rmtree(backup_dir, ignore_errors=True)


__all__ = [
    "BigOverlaySession",
    "OverlaySessionProtocol",
]
