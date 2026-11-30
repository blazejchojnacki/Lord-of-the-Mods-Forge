"""
@file src/lotm_forge/core/write_guard.py
@brief Thread-safe coordinator preventing overlapping writes and open-archive overwrites

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .errors import ArchiveIOError

type WriteTargetKind = Literal["file", "directory"]


def _resolve_path(path: str | os.PathLike[str]) -> Path:
    """Resolve `path` or raise `ArchiveIOError` if OS resolution fails."""
    raw = Path(path)
    try:
        return raw.resolve()
    except OSError as exc:
        raise ArchiveIOError(
            f"Unable to resolve path '{raw}'.",
            str(exc),
        ) from exc


def _normalized_parts(resolved: Path) -> tuple[str, ...]:
    """Return platform-normalized path components for safe prefix comparisons."""
    return Path(os.path.normcase(str(resolved))).parts


def _is_same_or_nested(
    candidate: tuple[str, ...],
    ancestor: tuple[str, ...],
) -> bool:
    """Return whether `candidate` equals `ancestor` or lies strictly inside it."""
    return len(candidate) >= len(ancestor) and candidate[: len(ancestor)] == ancestor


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
        return _is_same_or_nested(parts_a, parts_b) or _is_same_or_nested(
            parts_b,
            parts_a,
        )
    if kind_a == "file":
        return _is_same_or_nested(parts_a, parts_b)
    return _is_same_or_nested(parts_b, parts_a)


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
        parts = _normalized_parts(_resolve_path(archive_path))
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
        parts = _normalized_parts(_resolve_path(target_path))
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
        resolved = _resolve_path(archive_path)
        parts = _normalized_parts(resolved)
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
        resolved = _resolve_path(target_path)
        parts = _normalized_parts(resolved)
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
