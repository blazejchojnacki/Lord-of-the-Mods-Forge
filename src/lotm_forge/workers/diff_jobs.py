"""
@file src/lotm_forge/workers/diff_jobs.py
@brief Background QRunnable jobs for BigDiff comparison, side-by-side previews,
       and delta patch export.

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

from lotm_forge.core.diff import (
    DiffSummary,
    compare_archives,
    create_delta_patch,
)
from lotm_forge.core.session import (
    ArchiveSessionProtocol,
    PreviewPayload,
    ProgressCallback,
)

from .archive_jobs import ExtractableArchiveSession
from .job_manager import DEFAULT_PROGRESS_INTERVAL_SEC, BaseJob, JobCategory


class CompareCallable(Protocol):
    """Callable protocol matching `lotm_forge.core.diff.compare_archives`."""

    def __call__(
        self,
        base_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        /,
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[DiffSummary, ExtractableArchiveSession, ExtractableArchiveSession]:
        """Compare two archives and return summary plus open sessions."""
        ...


class PatchCallable(Protocol):
    """Callable protocol matching `lotm_forge.core.diff.create_delta_patch`."""

    def __call__(
        self,
        base_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        /,
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        """Create a delta patch `.big` archive and return its resolved path."""
        ...


@dataclass(frozen=True, slots=True)
class CompareArchivesResult:
    """
    Result emitted by `CompareArchivesJob` with summary and open preview sessions.

    Attributes
    ----------
    summary : DiffSummary
        Categorized diff records and counts.
    base_session : ExtractableArchiveSession
        Open session for the baseline archive.
    target_session : ExtractableArchiveSession
        Open session for the target archive.
    """

    summary: DiffSummary
    base_session: ExtractableArchiveSession
    target_session: ExtractableArchiveSession


@dataclass(frozen=True, slots=True)
class ReadDiffPreviewResult:
    """
    Result emitted by `ReadDiffPreviewJob` with base and target preview payloads.

    Attributes
    ----------
    entry_name : str
        Virtual path of the previewed entry.
    base_payload : PreviewPayload | None
        Memory-capped payload from the base archive, or ``None`` if absent.
    target_payload : PreviewPayload | None
        Memory-capped payload from the target archive, or ``None`` if absent.
    """

    entry_name: str
    base_payload: PreviewPayload | None
    target_payload: PreviewPayload | None


@dataclass(frozen=True, slots=True)
class CreatePatchResult:
    """
    Result emitted by `CreatePatchJob` after exporting a delta patch archive.

    Attributes
    ----------
    base_path : pathlib.Path
        Baseline archive path used for comparison.
    target_path : pathlib.Path
        Target archive path providing added and modified payloads.
    output_file : pathlib.Path
        Resolved filesystem path of the generated patch `.big`.
    filter_pattern : str
        Optional glob filter applied during patch creation.
    """

    base_path: Path
    target_path: Path
    output_file: Path
    filter_pattern: str


class CompareArchivesJob(BaseJob):
    """
    Background job comparing two BIG4 archives and opening both for preview.

    Parameters
    ----------
    base_path : str | os.PathLike[str]
        Baseline `.big` archive path.
    target_path : str | os.PathLike[str]
        Target `.big` archive path.
    filter_pattern : str, default=""
        Optional glob pattern restricting compared entries.
    compare_fn : CompareCallable | None, default=None
        Optional comparison callable override for dependency injection.
    """

    def __init__(
        self,
        base_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        compare_fn: CompareCallable | None = None,
        progress_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._base_path = Path(base_path)
        self._target_path = Path(target_path)
        self._filter_pattern = filter_pattern
        self._compare_fn: CompareCallable = (
            compare_fn if compare_fn is not None else compare_archives
        )
        super().__init__(
            f"compare '{self._base_path.name}' vs '{self._target_path.name}'",
            progress_interval_sec=progress_interval_sec,
            clock=clock,
        )

    @property
    def base_path(self) -> Path:
        """Baseline archive path targeted by this job."""
        return self._base_path

    @property
    def target_path(self) -> Path:
        """Target archive path targeted by this job."""
        return self._target_path

    def execute(self) -> CompareArchivesResult:
        """Run BIG4 diff and ensure opened sessions close on cancel or error."""
        summary, base_session, target_session = self._compare_fn(
            self._base_path,
            self._target_path,
            filter_pattern=self._filter_pattern,
            progress_callback=self.make_progress_callback(),
        )
        try:
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        except BaseException:
            try:
                target_session.close()
            finally:
                base_session.close()
            raise
        return CompareArchivesResult(
            summary=summary,
            base_session=base_session,
            target_session=target_session,
        )


class ReadDiffPreviewJob(BaseJob):
    """
    Background job reading side-by-side preview slices from base/target sessions.

    Parameters
    ----------
    entry_name : str
        Virtual path of the entry to preview.
    max_bytes : int
        Maximum number of bytes buffered per side.
    base_session : ArchiveSessionProtocol | None, default=None
        Optional baseline archive session (``None`` for added entries).
    target_session : ArchiveSessionProtocol | None, default=None
        Optional target archive session (``None`` for removed entries).
    """

    def __init__(
        self,
        entry_name: str,
        max_bytes: int,
        *,
        base_session: ArchiveSessionProtocol | None = None,
        target_session: ArchiveSessionProtocol | None = None,
    ) -> None:
        self._entry_name = entry_name
        self._max_bytes = max_bytes
        self._base_session = base_session
        self._target_session = target_session
        leased = tuple(
            sess for sess in (base_session, target_session) if sess is not None
        )
        super().__init__(
            f"preview diff '{entry_name}'",
            sessions=leased,
            category=JobCategory.BACKGROUND,
        )

    @property
    def entry_name(self) -> str:
        """Virtual archive path targeted for side-by-side preview."""
        return self._entry_name

    def execute(self) -> ReadDiffPreviewResult:
        """Read memory-capped payloads from each present side of the comparison."""
        base_payload: PreviewPayload | None = None
        target_payload: PreviewPayload | None = None
        if self._base_session is not None:
            base_payload = self._base_session.read_preview(
                self._entry_name,
                self._max_bytes,
            )
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        if self._target_session is not None:
            target_payload = self._target_session.read_preview(
                self._entry_name,
                self._max_bytes,
            )
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return ReadDiffPreviewResult(
            entry_name=self._entry_name,
            base_payload=base_payload,
            target_payload=target_payload,
        )


class CreatePatchJob(BaseJob):
    """
    Background job exporting added and modified entries into a delta patch `.big`.

    Parameters
    ----------
    base_path : str | os.PathLike[str]
        Baseline `.big` archive path.
    target_path : str | os.PathLike[str]
        Target `.big` archive path.
    output_file : str | os.PathLike[str]
        Destination delta patch `.big` path.
    filter_pattern : str, default=""
        Optional glob filter restricting packed entries.
    patch_fn : PatchCallable | None, default=None
        Optional patch export callable override for dependency injection.
    progress_interval_sec : float, default=DEFAULT_PROGRESS_INTERVAL_SEC
        Minimum interval in seconds between emitted progress updates.
    clock : Callable[[], float] | None, default=None
        Optional monotonic clock override for deterministic throttling tests.
    """

    def __init__(
        self,
        base_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        patch_fn: PatchCallable | None = None,
        progress_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._base_path = Path(base_path)
        self._target_path = Path(target_path)
        self._output_file = Path(output_file)
        self._filter_pattern = filter_pattern
        self._patch_fn: PatchCallable = (
            patch_fn if patch_fn is not None else create_delta_patch
        )
        super().__init__(
            f"create patch '{self._output_file.name}'",
            progress_interval_sec=progress_interval_sec,
            clock=clock,
        )

    def execute(self) -> CreatePatchResult:
        """Create the delta patch with throttled progress and cooperative cancel."""
        resolved_out = self._patch_fn(
            self._base_path,
            self._target_path,
            self._output_file,
            filter_pattern=self._filter_pattern,
            progress_callback=self.make_progress_callback(),
        )
        return CreatePatchResult(
            base_path=self._base_path,
            target_path=self._target_path,
            output_file=resolved_out,
            filter_pattern=self._filter_pattern,
        )


__all__ = [
    "CompareArchivesJob",
    "CompareArchivesResult",
    "CompareCallable",
    "CreatePatchJob",
    "CreatePatchResult",
    "PatchCallable",
    "ReadDiffPreviewJob",
    "ReadDiffPreviewResult",
]
