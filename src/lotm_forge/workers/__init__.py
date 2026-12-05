"""
@file src/lotm_forge/workers/__init__.py
@brief Background worker infrastructure and archive QRunnable jobs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from .archive_jobs import (
    CheckOverwritesJob,
    CheckOverwritesResult,
    ExtractableArchiveSession,
    ExtractArchiveJob,
    ExtractArchiveResult,
    ExtractEntryJob,
    ExtractEntryResult,
    OpenArchiveJob,
    OpenArchiveResult,
    PackCallable,
    PackDirectoryJob,
    PackDirectoryResult,
    ReadPreviewJob,
    ReadPreviewResult,
    SessionFactory,
)
from .diff_jobs import (
    CompareArchivesJob,
    CompareArchivesResult,
    CompareCallable,
    CreatePatchJob,
    CreatePatchResult,
    PatchCallable,
    ReadDiffPreviewJob,
    ReadDiffPreviewResult,
)
from .job_manager import (
    DEFAULT_PROGRESS_INTERVAL_SEC,
    BaseJob,
    CancelToken,
    JobCategory,
    JobHandle,
    JobManager,
    JobSignals,
    ProgressThrottler,
)
from .overlay_jobs import (
    OpenOverlayJob,
    OpenOverlayResult,
    OverlayFactory,
    OverlaySource,
    default_open_overlay,
)

__all__ = [
    "DEFAULT_PROGRESS_INTERVAL_SEC",
    "BaseJob",
    "CancelToken",
    "CheckOverwritesJob",
    "CheckOverwritesResult",
    "CompareArchivesJob",
    "CompareArchivesResult",
    "CompareCallable",
    "CreatePatchJob",
    "CreatePatchResult",
    "ExtractArchiveJob",
    "ExtractArchiveResult",
    "ExtractEntryJob",
    "ExtractEntryResult",
    "ExtractableArchiveSession",
    "JobCategory",
    "JobHandle",
    "JobManager",
    "JobSignals",
    "OpenArchiveJob",
    "OpenArchiveResult",
    "OpenOverlayJob",
    "OpenOverlayResult",
    "OverlayFactory",
    "OverlaySource",
    "PackCallable",
    "PackDirectoryJob",
    "PackDirectoryResult",
    "PatchCallable",
    "ProgressThrottler",
    "ReadDiffPreviewJob",
    "ReadDiffPreviewResult",
    "ReadPreviewJob",
    "ReadPreviewResult",
    "SessionFactory",
    "default_open_overlay",
]
