"""
@file src/lotm_forge/core/write_guard.py
@brief Thread-safe guard preventing overlapping writes and open-archive overwrites.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .errors import ArchiveIOError
from .paths import is_same_or_nested_path, normalized_path_parts, resolve_path

type WriteTargetKind = Literal["file", "directory"]


def _writes_conflict(
    parts_a: tuple[str, ...],
    kind_a: WriteTargetKind,
    parts_b: tuple[str, ...],
    kind_b: WriteTargetKind,
) -> bool:
    """Return whether two active write targets overlap on the filesystem."""
    if kind_a == "file" and kind_b == "file":
        return parts_a == parts_b
    if kind_a == "directory" and kind_b == "directory":
        return is_same_or_nested_path(parts_a, parts_b) or is_same_or_nested_path(
            parts_b,
            parts_a,
        )
    if kind_a == "file":
        return is_same_or_nested_path(parts_a, parts_b)
    return is_same_or_nested_path(parts_b, parts_a)


@dataclass(frozen=True, slots=True)
class _WriteLease:
    """Active write reservation tracked by `WritePathGuard`."""

    lease_id: str
    path: Path
    parts: tuple[str, ...]
    kind: WriteTargetKind
    description: str


@dataclass(frozen=True, slots=True)
class _OpenArchiveLease:
    """Active open-or-opening archive reservation tracked by `WritePathGuard`."""

    lease_id: str
    path: Path
    parts: tuple[str, ...]


def _format_write_conflict_detail(
    requested_path: Path,
    requested_desc: str,
    active: _WriteLease,
) -> str:
    """Format technical conflict details for error dialogs and logs."""
    req_part = (
        f"{requested_path} ({requested_desc})"
        if requested_desc
        else str(requested_path)
    )
    active_part = (
        f"{active.path} ({active.description})"
        if active.description
        else str(active.path)
    )
    return f"Requested write: {req_part}; active write: {active_part}"


class WritePathGuard:
    """
    Thread-safe registry coordinating open archives and active write targets.

    Notes
    -----
    Enforces three filesystem safety invariants across concurrent background jobs:

    - A file write (e.g., packing a `.big` or single-entry extraction) cannot
      overwrite a `.big` archive that is currently open or being opened.
    - An archive cannot be opened while an active file write is writing to it.
    - Two concurrent write jobs cannot target overlapping paths (identical files,
      identical/nested directories, or a file inside an active directory target).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._write_leases: dict[str, _WriteLease] = {}
        self._open_archives: dict[str, _OpenArchiveLease] = {}

    @property
    def active_write_count(self) -> int:
        """Number of currently active write leases."""
        with self._lock:
            return len(self._write_leases)

    @property
    def open_archive_count(self) -> int:
        """Number of currently active open-archive leases."""
        with self._lock:
            return len(self._open_archives)

    def has_active_writes(self) -> bool:
        """Return whether at least one write lease is currently held."""
        return self.active_write_count > 0

    def is_archive_open(self, archive_path: str | os.PathLike[str]) -> bool:
        """
        Return whether `archive_path` currently has an active open lease.

        Parameters
        ----------
        archive_path : str | os.PathLike[str]
            Filesystem path to check.

        Returns
        -------
        bool
            ``True`` if at least one open-archive lease matches `archive_path`.
        """
        parts = normalized_path_parts(resolve_path(archive_path))
        with self._lock:
            return any(lease.parts == parts for lease in self._open_archives.values())

    def is_write_target_active(
        self,
        target_path: str | os.PathLike[str],
        *,
        kind: WriteTargetKind = "file",
    ) -> bool:
        """
        Return whether any active write lease conflicts with `target_path`.

        Parameters
        ----------
        target_path : str | os.PathLike[str]
            Destination file or directory path to test.
        kind : WriteTargetKind, default="file"
            Whether `target_path` represents a ``"file"`` or ``"directory"``.

        Returns
        -------
        bool
            ``True`` if an active write overlaps `target_path`.
        """
        parts = normalized_path_parts(resolve_path(target_path))
        with self._lock:
            return any(
                _writes_conflict(parts, kind, lease.parts, lease.kind)
                for lease in self._write_leases.values()
            )

    def acquire_open_archive(
        self,
        archive_path: str | os.PathLike[str],
    ) -> str:
        """
        Register an open or opening archive path if no file write targets it.

        Parameters
        ----------
        archive_path : str | os.PathLike[str]
            Archive path being opened or held open in a workspace tab.

        Returns
        -------
        str
            Unique lease identifier to pass to `release_open_archive`.

        Raises
        ------
        ArchiveIOError
            If an active file write is currently targeting `archive_path`.
        """
        resolved = resolve_path(archive_path)
        parts = normalized_path_parts(resolved)
        with self._lock:
            for active in self._write_leases.values():
                if active.kind == "file" and active.parts == parts:
                    raise ArchiveIOError(
                        f"Cannot open '{resolved.name}' while another operation "
                        "is writing to it.",
                        str(resolved),
                    )
            lease_id = uuid.uuid4().hex
            self._open_archives[lease_id] = _OpenArchiveLease(
                lease_id=lease_id,
                path=resolved,
                parts=parts,
            )
            return lease_id

    def release_open_archive(self, lease_id: str) -> bool:
        """
        Release a previously acquired open-archive lease idempotently.

        Parameters
        ----------
        lease_id : str
            Lease identifier returned by `acquire_open_archive`.

        Returns
        -------
        bool
            ``True`` if the lease was active and removed, ``False`` otherwise.
        """
        with self._lock:
            return self._open_archives.pop(lease_id, None) is not None

    def acquire_open_archives(
        self,
        archive_paths: Iterable[str | os.PathLike[str]],
    ) -> tuple[str, ...]:
        """
        Atomically register open-archive leases for multiple paths at once.

        Resolves and validates every path before mutating internal state so a
        conflict or unresolvable path never leaves partial leases behind.
        Duplicate resolved paths within the same batch are deduplicated.

        Parameters
        ----------
        archive_paths : Iterable[str | os.PathLike[str]]
            Archive paths to protect (e.g., all `.big` files in a `BigOverlay`
            or both sides of a `BigDiff` comparison).

        Returns
        -------
        tuple[str, ...]
            Lease identifiers to pass to `release_open_archives`.

        Raises
        ------
        ArchiveIOError
            If any path cannot be resolved or is targeted by an active file write.
        """
        unique_entries: list[tuple[Path, tuple[str, ...]]] = []
        seen_parts: set[tuple[str, ...]] = set()
        for raw_path in archive_paths:
            resolved = resolve_path(raw_path)
            parts = normalized_path_parts(resolved)
            if parts not in seen_parts:
                seen_parts.add(parts)
                unique_entries.append((resolved, parts))

        if not unique_entries:
            return ()

        with self._lock:
            for resolved, parts in unique_entries:
                for active in self._write_leases.values():
                    if active.kind == "file" and active.parts == parts:
                        raise ArchiveIOError(
                            f"Cannot open '{resolved.name}' while another operation "
                            "is writing to it.",
                            str(resolved),
                        )

            lease_ids: list[str] = []
            for resolved, parts in unique_entries:
                lease_id = uuid.uuid4().hex
                self._open_archives[lease_id] = _OpenArchiveLease(
                    lease_id=lease_id,
                    path=resolved,
                    parts=parts,
                )
                lease_ids.append(lease_id)
            return tuple(lease_ids)

    def release_open_archives(self, lease_ids: Iterable[str]) -> int:
        """
        Release multiple open-archive leases atomically and idempotently.

        Parameters
        ----------
        lease_ids : Iterable[str]
            Lease identifiers returned by `acquire_open_archives`.

        Returns
        -------
        int
            Number of active leases removed.
        """
        removed = 0
        with self._lock:
            for lease_id in lease_ids:
                if self._open_archives.pop(lease_id, None) is not None:
                    removed += 1
        return removed

    def acquire_write(
        self,
        target_path: str | os.PathLike[str],
        *,
        kind: WriteTargetKind,
        description: str = "",
    ) -> str:
        """
        Reserve a destination file or directory for exclusive write access.

        Parameters
        ----------
        target_path : str | os.PathLike[str]
            Destination file or directory path for the write operation.
        kind : WriteTargetKind
            ``"file"`` for single-file writes (packing, single-entry extract) or
            ``"directory"`` for subtree/full-archive directory extractions.
        description : str, default=""
            Short operation label recorded for conflict diagnostics.

        Returns
        -------
        str
            Unique lease identifier to pass to `release_write`.

        Raises
        ------
        ArchiveIOError
            If `target_path` is an open archive or overlaps an active write job.
        """
        resolved = resolve_path(target_path)
        parts = normalized_path_parts(resolved)
        with self._lock:
            if kind == "file":
                for open_lease in self._open_archives.values():
                    if open_lease.parts == parts:
                        raise ArchiveIOError(
                            f"Cannot overwrite '{resolved.name}' because it is "
                            "currently open. Close the archive tab first and "
                            "try again.",
                            str(resolved),
                        )

            for active in self._write_leases.values():
                if _writes_conflict(parts, kind, active.parts, active.kind):
                    raise ArchiveIOError(
                        f"Another operation is already writing to '{active.path}'. "
                        "Wait for it to finish or choose a different destination.",
                        _format_write_conflict_detail(
                            resolved,
                            description,
                            active,
                        ),
                    )

            lease_id = uuid.uuid4().hex
            self._write_leases[lease_id] = _WriteLease(
                lease_id=lease_id,
                path=resolved,
                parts=parts,
                kind=kind,
                description=description,
            )
            return lease_id

    def release_write(self, lease_id: str) -> bool:
        """
        Release a previously acquired write-target lease idempotently.

        Parameters
        ----------
        lease_id : str
            Lease identifier returned by `acquire_write`.

        Returns
        -------
        bool
            ``True`` if the lease was active and removed, ``False`` otherwise.
        """
        with self._lock:
            return self._write_leases.pop(lease_id, None) is not None


__all__ = [
    "WritePathGuard",
    "WriteTargetKind",
]
