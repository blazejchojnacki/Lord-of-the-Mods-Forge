"""
@file src/lotm_forge/core/pipeline.py
@brief Document origins, thread-safe staged archive edits, and ArchiveEditor export.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from lotm.big import BigArchive, BigOverlay, ProgressReport
from lotm.pipeline import ArchiveEditor

from .errors import ArchiveValidationError, raise_translated_archive_error
from .overlay import BigOverlaySession
from .paths import normalize_virtual_path, resolve_path
from .session import (
    BigArchiveSession,
    ProgressCallback,
    _report_to_info,
)


@dataclass(frozen=True, slots=True)
class DiskOrigin:
    """
    Document origin backed by a standalone configuration file on disk.

    Attributes
    ----------
    file_path : pathlib.Path
        Filesystem path of the `.ini`, `.inc`, or `.str` file.
    """

    file_path: Path


@dataclass(frozen=True, slots=True)
class ArchiveOrigin:
    """
    Document origin backed by an entry inside an open archive or overlay workspace.

    Attributes
    ----------
    workspace_id : str
        Identifier linking the editor to its originating workspace `StagedPatchStore`.
    source_archives : tuple[pathlib.Path, ...]
        Mounted `.big` archive paths backing the source workspace.
    source_label : str
        Human-readable label of the parent archive or overlay tab.
    entry_name : str
        Canonical BIG4 virtual entry path inside the workspace.
    is_overlay : bool
        ``True`` if sourced from a `BigOverlaySession`, ``False`` for single `.big`.
    """

    workspace_id: str
    source_archives: tuple[Path, ...]
    source_label: str
    entry_name: str
    is_overlay: bool


type DocumentOrigin = DiskOrigin | ArchiveOrigin


@dataclass(frozen=True, slots=True)
class StagedEntry:
    """
    Immutable staged modification ready for export into a patch or rebuilt `.big`.

    Attributes
    ----------
    virtual_path : str
        Normalized BIG4 backslash-separated virtual entry path.
    data : bytes
        Serialized entry bytes.
    encoding : str
        Encoding used to serialize `data` (e.g., ``"utf-8"``, ``"cp1252"``).
    """

    virtual_path: str
    data: bytes
    encoding: str


def _canonical_staged_key(virtual_path: str) -> tuple[str, str]:
    """Return `(case_folded_key, canonical_big4_path)` or raise validation error."""
    if not virtual_path.strip():
        raise ArchiveValidationError("Staged virtual entry path cannot be empty.")
    segments = normalize_virtual_path(virtual_path)
    if not segments:
        raise ArchiveValidationError("Staged virtual entry path cannot be empty.")
    canonical = "\\".join(segments)
    return canonical.lower(), canonical


class StagedPatchStore:
    """
    Thread-safe per-workspace store holding staged `.ini`/`.inc`/`.str` edits.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, StagedEntry] = {}

    def stage(
        self,
        virtual_path: str,
        data: bytes,
        encoding: str,
    ) -> StagedEntry:
        """
        Add or replace staged entry bytes for `virtual_path`.

        Parameters
        ----------
        virtual_path : str
            Virtual archive entry path (normalized to BIG4 backslashes).
        data : bytes
            Serialized payload bytes to stage.
        encoding : str
            Character encoding associated with `data`.

        Returns
        -------
        StagedEntry
            Stored immutable entry record.
        """
        key, canonical = _canonical_staged_key(virtual_path)
        record = StagedEntry(
            virtual_path=canonical,
            data=bytes(data),
            encoding=encoding,
        )
        with self._lock:
            self._entries[key] = record
        return record

    def unstage(self, virtual_path: str) -> bool:
        """
        Remove a staged entry by `virtual_path` if present.

        Parameters
        ----------
        virtual_path : str
            Virtual archive entry path to remove from staging.

        Returns
        -------
        bool
            ``True`` if an entry existed and was removed, ``False`` otherwise.
        """
        key, _canonical = _canonical_staged_key(virtual_path)
        with self._lock:
            return self._entries.pop(key, None) is not None

    def get(self, virtual_path: str) -> StagedEntry | None:
        """
        Return the staged entry for `virtual_path`, or ``None`` if unstaged.

        Parameters
        ----------
        virtual_path : str
            Virtual archive entry path to look up.

        Returns
        -------
        StagedEntry | None
            Stored entry snapshot when staged, otherwise ``None``.
        """
        key, _canonical = _canonical_staged_key(virtual_path)
        with self._lock:
            return self._entries.get(key)

    def has_entry(self, virtual_path: str) -> bool:
        """
        Return ``True`` if `virtual_path` currently has staged edits.

        Parameters
        ----------
        virtual_path : str
            Virtual archive entry path to check.

        Returns
        -------
        bool
            ``True`` when staged bytes exist for `virtual_path`.
        """
        return self.get(virtual_path) is not None

    def entries(self) -> tuple[StagedEntry, ...]:
        """
        Return all staged entries sorted case-insensitively by virtual path.

        Returns
        -------
        tuple[StagedEntry, ...]
            Sorted tuple of staged entry snapshots.
        """
        with self._lock:
            ordered_keys = sorted(self._entries)
            return tuple(self._entries[key] for key in ordered_keys)

    @property
    def total_bytes(self) -> int:
        """Combined byte size of all currently staged entries."""
        with self._lock:
            return sum(len(entry.data) for entry in self._entries.values())

    @property
    def count(self) -> int:
        """Number of currently staged entries."""
        with self._lock:
            return len(self._entries)

    def clear(self) -> int:
        """
        Discard all staged entries and return the number of entries cleared.

        Returns
        -------
        int
            Number of staged entries discarded.
        """
        with self._lock:
            removed = len(self._entries)
            self._entries.clear()
            return removed


def export_staged_archive(
    source: str | os.PathLike[str] | BigArchiveSession | BigOverlaySession,
    staged: Sequence[StagedEntry],
    output_file: str | os.PathLike[str],
    *,
    patch_only: bool,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    """
    Export staged modifications into a standalone delta patch or full rebuilt `.big`.

    Instantiates a short-lived `lotm.pipeline.ArchiveEditor` on the calling thread,
    applies each `StagedEntry` via `put_bytes()`, and writes atomically using
    `save_patch()` (`patch_only=True`) or streaming `save()` (`patch_only=False`).

    Parameters
    ----------
    source : str | os.PathLike[str] | BigArchiveSession | BigOverlaySession
        Originating `.big` path or open session providing untouched base entries.
    staged : Sequence[StagedEntry]
        Non-empty sequence of staged modifications to pack.
    output_file : str | os.PathLike[str]
        Destination `.big` archive path.
    patch_only : bool
        When ``True``, writes a minimal delta patch containing only staged entries;
        when ``False``, streams untouched source entries alongside staged edits.
    progress_callback : ProgressCallback | None, default=None
        Optional callback receiving `ProgressInfo`; return ``False`` to cancel.

    Returns
    -------
    pathlib.Path
        Resolved filesystem path of the created `.big` archive.
    """
    if not staged:
        raise ArchiveValidationError("No staged edits to export.")

    out_path = Path(output_file)
    native_source: Path | BigArchive | BigOverlay
    if isinstance(source, BigArchiveSession):
        native_source = source._require_archive()
    elif isinstance(source, BigOverlaySession):
        native_source = source._require_overlay()
    else:
        native_source = Path(source)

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
        with ArchiveEditor(native_source) as editor:
            for item in staged:
                editor.put_bytes(item.virtual_path, item.data)
            if patch_only:
                editor.save_patch(out_path, progress_callback=native_callback)
            else:
                editor.save(out_path, progress_callback=native_callback)
    except Exception as exc:
        raise_translated_archive_error(
            exc,
            f"export staged archive '{out_path.name}'",
            was_cancelled=was_cancelled,
        )

    return resolve_path(out_path)


__all__ = [
    "ArchiveOrigin",
    "DiskOrigin",
    "DocumentOrigin",
    "StagedEntry",
    "StagedPatchStore",
    "export_staged_archive",
]
