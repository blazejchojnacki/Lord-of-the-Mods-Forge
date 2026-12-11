"""
@file src/lotm_forge/core/diff.py
@brief Pure-Python BIG4 archive comparison and delta patch facade over lotm.big.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from lotm.big import ProgressReport, create_patch, diff

from .errors import raise_translated_archive_error
from .paths import resolve_path
from .session import (
    BigArchiveSession,
    ProgressCallback,
    ProgressInfo,
)


class DiffStatus(StrEnum):
    """Categorization of an archive entry across a base-to-target comparison."""

    ADDED = "added"
    MODIFIED = "modified"
    REMOVED = "removed"
    UNCHANGED = "unchanged"


@dataclass(frozen=True, slots=True)
class DiffEntryInfo:
    """
    Immutable comparison record for a single virtual path across two archives.

    Attributes
    ----------
    name : str
        Virtual BIG4 path of the compared entry.
    status : DiffStatus
        Comparison category (`ADDED`, `MODIFIED`, `REMOVED`, or `UNCHANGED`).
    base_size : int | None
        Payload size in bytes in the base archive, or ``None`` if added.
    target_size : int | None
        Payload size in bytes in the target archive, or ``None`` if removed.
    base_offset : int | None
        Physical offset in the base archive, or ``None`` if added.
    target_offset : int | None
        Physical offset in the target archive, or ``None`` if removed.
    """

    name: str
    status: DiffStatus
    base_size: int | None
    target_size: int | None
    base_offset: int | None
    target_offset: int | None

    @property
    def size_delta(self) -> int | None:
        """Signed byte delta (``target_size - base_size``) when present in both."""
        if self.base_size is None or self.target_size is None:
            return None
        return self.target_size - self.base_size

    @property
    def extension(self) -> str:
        """Lowercase file extension including leading dot, or ``""`` if absent."""
        normalized = self.name.replace("\\", "/")
        filename = normalized.rsplit("/", maxsplit=1)[-1]
        dot_index = filename.rfind(".")
        if dot_index <= 0:
            return ""
        return filename[dot_index:].lower()


@dataclass(frozen=True, slots=True)
class DiffSummary:
    """
    Immutable snapshot summarizing a completed `BigDiff` comparison.

    Attributes
    ----------
    base_path : pathlib.Path
        Resolved filesystem path of the baseline `.big` archive.
    target_path : pathlib.Path
        Resolved filesystem path of the target/modified `.big` archive.
    filter_pattern : str
        Optional glob filter applied during comparison (empty when unfiltered).
    entries : tuple[DiffEntryInfo, ...]
        Deterministically sorted comparison records for all evaluated entries.
    added_count : int
        Number of entries present only in the target archive.
    modified_count : int
        Number of entries present in both archives with differing content.
    removed_count : int
        Number of entries present only in the base archive.
    unchanged_count : int
        Number of entries present in both archives with identical content.
    """

    base_path: Path
    target_path: Path
    filter_pattern: str
    entries: tuple[DiffEntryInfo, ...]
    added_count: int
    modified_count: int
    removed_count: int
    unchanged_count: int

    @property
    def total_count(self) -> int:
        """Total number of compared entries across all categories."""
        return len(self.entries)

    @property
    def has_differences(self) -> bool:
        """Whether any entries were added, modified, or removed."""
        return (self.added_count + self.modified_count + self.removed_count) > 0

    @property
    def has_patchable_entries(self) -> bool:
        """Whether at least one added or modified entry can be exported to a patch."""
        return (self.added_count + self.modified_count) > 0

    @property
    def patch_payload_bytes(self) -> int:
        """Combined payload size in bytes of all added and modified target entries."""
        return sum(
            entry.target_size or 0
            for entry in self.entries
            if entry.status in (DiffStatus.ADDED, DiffStatus.MODIFIED)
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


def compare_archives(
    base_path: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    *,
    filter_pattern: str = "",
    progress_callback: ProgressCallback | None = None,
) -> tuple[DiffSummary, BigArchiveSession, BigArchiveSession]:
    """
    Compare two BIG4 archives and return a `DiffSummary` alongside open sessions.

    Both archives are opened once and returned so the caller (such as `DiffTab`)
    can immediately serve zero-disk side-by-side previews without re-indexing.

    Parameters
    ----------
    base_path : str | os.PathLike[str]
        Path to the baseline `.big` archive.
    target_path : str | os.PathLike[str]
        Path to the target/modified `.big` archive.
    filter_pattern : str, default=""
        Optional glob pattern restricting which entries are compared.
    progress_callback : ProgressCallback | None, default=None
        Optional callback receiving `ProgressInfo`; return ``False`` to cancel.

    Returns
    -------
    tuple[DiffSummary, BigArchiveSession, BigArchiveSession]
        Tuple of ``(summary, base_session, target_session)``.

    Raises
    ------
    ArchiveNotFoundError
        If `base_path` or `target_path` does not exist.
    ArchiveFormatError
        If either archive header or index is malformed.
    OperationCancelledError
        If `progress_callback` returns ``False``.
    ArchiveIOError
        If opening or comparing the archives fails.
    """
    resolved_base = resolve_path(base_path)
    resolved_target = resolve_path(target_path)

    base_session = BigArchiveSession(resolved_base)
    target_session: BigArchiveSession | None = None
    try:
        target_session = BigArchiveSession(resolved_target)
        base_native = base_session._require_archive()
        target_native = target_session._require_archive()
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
            native_result = diff(
                base_native,
                target_native,
                filter_pattern=filter_pattern or None,
                progress_callback=native_callback,
            )
        except Exception as exc:
            raise_translated_archive_error(
                exc,
                f"compare '{resolved_base.name}' and '{resolved_target.name}'",
                was_cancelled=was_cancelled,
            )

        records: list[DiffEntryInfo] = []
        for entry in native_result.added:
            records.append(
                DiffEntryInfo(
                    name=entry.name,
                    status=DiffStatus.ADDED,
                    base_size=None,
                    target_size=entry.size,
                    base_offset=None,
                    target_offset=entry.offset,
                ),
            )
        for mod_entry in native_result.modified:
            records.append(
                DiffEntryInfo(
                    name=mod_entry.name,
                    status=DiffStatus.MODIFIED,
                    base_size=mod_entry.base_entry.size,
                    target_size=mod_entry.target_entry.size,
                    base_offset=mod_entry.base_entry.offset,
                    target_offset=mod_entry.target_entry.offset,
                ),
            )
        for entry in native_result.removed:
            records.append(
                DiffEntryInfo(
                    name=entry.name,
                    status=DiffStatus.REMOVED,
                    base_size=entry.size,
                    target_size=None,
                    base_offset=entry.offset,
                    target_offset=None,
                ),
            )

        base_lookup = (
            {
                entry.name.replace("/", "\\").lower(): entry
                for entry in base_session.get_entries(filter_pattern)
            }
            if native_result.unchanged
            else {}
        )
        for entry in native_result.unchanged:
            base_match = base_lookup.get(entry.name.replace("/", "\\").lower())
            records.append(
                DiffEntryInfo(
                    name=entry.name,
                    status=DiffStatus.UNCHANGED,
                    base_size=base_match.size if base_match is not None else entry.size,
                    target_size=entry.size,
                    base_offset=(
                        base_match.offset if base_match is not None else entry.offset
                    ),
                    target_offset=entry.offset,
                ),
            )

        records.sort(key=lambda item: (item.name.lower(), item.name))
        summary = DiffSummary(
            base_path=resolved_base,
            target_path=resolved_target,
            filter_pattern=filter_pattern,
            entries=tuple(records),
            added_count=len(native_result.added),
            modified_count=len(native_result.modified),
            removed_count=len(native_result.removed),
            unchanged_count=len(native_result.unchanged),
        )
        return summary, base_session, target_session
    except BaseException:
        try:
            if target_session is not None:
                target_session.close()
        finally:
            base_session.close()
        raise


def create_delta_patch(
    base_path: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    output_file: str | os.PathLike[str],
    *,
    filter_pattern: str = "",
    progress_callback: ProgressCallback | None = None,
) -> Path:
    """
    Export all added and modified entries between two BIG4 archives into a patch.

    Parameters
    ----------
    base_path : str | os.PathLike[str]
        Path to the baseline `.big` archive.
    target_path : str | os.PathLike[str]
        Path to the target/modified `.big` archive.
    output_file : str | os.PathLike[str]
        Destination path for the standalone delta patch `.big` archive.
    filter_pattern : str, default=""
        Optional glob filter restricting which entries are packed.
    progress_callback : ProgressCallback | None, default=None
        Optional callback receiving `ProgressInfo`; return ``False`` to cancel.

    Returns
    -------
    pathlib.Path
        Resolved filesystem path of the created patch archive.

    Raises
    ------
    ArchiveNotFoundError
        If an input archive or destination parent directory does not exist.
    ArchiveValidationError
        If `output_file` aliases an open/input archive or paths collide.
    OperationCancelledError
        If `progress_callback` returns ``False``.
    ArchiveIOError
        If reading inputs or writing the patch archive fails.
    """
    resolved_base = resolve_path(base_path)
    resolved_target = resolve_path(target_path)
    out_path = Path(output_file)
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
        create_patch(
            resolved_base,
            resolved_target,
            out_path,
            filter_pattern=filter_pattern or None,
            progress_callback=native_callback,
        )
    except Exception as exc:
        raise_translated_archive_error(
            exc,
            f"create delta patch '{out_path.name}'",
            was_cancelled=was_cancelled,
        )

    return resolve_path(out_path)


class BigDiffService:
    """
    Pure-Python service facade grouping BIG4 archive comparison and patch export.
    """

    def compare(
        self,
        base_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[DiffSummary, BigArchiveSession, BigArchiveSession]:
        """Compare `base_path` against `target_path` and return summary + sessions."""
        return compare_archives(
            base_path,
            target_path,
            filter_pattern=filter_pattern,
            progress_callback=progress_callback,
        )

    def create_patch(
        self,
        base_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        """Create a standalone delta patch `.big` containing added/modified entries."""
        return create_delta_patch(
            base_path,
            target_path,
            output_file,
            filter_pattern=filter_pattern,
            progress_callback=progress_callback,
        )


__all__ = [
    "BigDiffService",
    "DiffEntryInfo",
    "DiffStatus",
    "DiffSummary",
    "compare_archives",
    "create_delta_patch",
]
