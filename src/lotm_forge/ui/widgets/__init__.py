"""
@file src/lotm_forge/ui/widgets/__init__.py
@brief Reusable desktop chrome widgets for Lord of the Mods Forge.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from .job_status_strip import JobStatusStrip
from .output_log_dock import DEFAULT_MAX_LOG_LINES, OutputLogDock
from .problems_dock import ProblemsDock
from .references_dock import ReferencesDock
from .tasks_dock import TasksDock
from .welcome_view import WelcomeView

__all__ = [
    "DEFAULT_MAX_LOG_LINES",
    "JobStatusStrip",
    "OutputLogDock",
    "ProblemsDock",
    "ReferencesDock",
    "TasksDock",
    "WelcomeView",
]
