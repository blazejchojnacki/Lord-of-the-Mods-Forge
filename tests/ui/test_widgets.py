"""
@file tests/ui/test_widgets.py
@brief pytest-qt unit tests for OutputLogDock, WelcomeView, and JobStatusStrip.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import pytest
from pytestqt.qtbot import QtBot

from lotm_forge.core.session import ProgressInfo
from lotm_forge.ui.widgets import (
    JobStatusStrip,
    OutputLogDock,
    WelcomeView,
)
from lotm_forge.workers.job_manager import JobManager


def test_output_log_dock_append_cap_and_clear(qtbot: QtBot) -> None:
    dock = OutputLogDock(max_lines=2)
    qtbot.addWidget(dock)

    assert dock.windowTitle() == "Output Log"
    assert dock.objectName() == "outputLogDock"
    assert dock.text_edit.isReadOnly() is True
    assert dock.log_text == ""

    dock.append_log("First line")
    assert "[INFO] First line" in dock.log_text

    dock.append_log("Second line", "warning")
    assert "[WARNING] Second line" in dock.log_text

    dock.append_log("Third line", "error")
    lines = dock.log_text.splitlines()
    assert len(lines) == 2
    assert "First line" not in dock.log_text
    assert "[ERROR] Third line" in lines[-1]

    dock.clear_button.click()
    assert dock.log_text == ""


def test_welcome_view_emits_quick_action_signals(qtbot: QtBot) -> None:
    view = WelcomeView()
    qtbot.addWidget(view)

    assert view.objectName() == "welcomeWidget"

    opened: list[bool] = []
    packed: list[bool] = []
    view.open_archive_requested.connect(lambda: opened.append(True))
    view.pack_directory_requested.connect(lambda: packed.append(True))

    view.open_button.click()
    view.pack_button.click()

    assert opened == [True]
    assert packed == [True]


def test_job_status_strip_lifecycle_and_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    manager = JobManager(max_threads=1)
    strip = JobStatusStrip(manager)
    qtbot.addWidget(strip)

    logs: list[tuple[str, str]] = []
    statuses: list[tuple[str, int]] = []
    strip.log_message.connect(lambda msg, lvl: logs.append((msg, lvl)))
    strip.status_message.connect(lambda msg, ms: statuses.append((msg, ms)))

    try:
        assert strip.is_busy is False

        strip._on_active_count_changed(1)
        assert strip.is_busy is True

        strip._on_job_started("j1", "extracting")
        assert strip.job_label.text() == "Working: extracting"
        assert strip.progress_bar.maximum() == 0

        strip._on_job_started("j2", "")
        assert strip.job_label.text() == "Working..."

        # Non-ProgressInfo payloads are ignored safely.
        strip._on_job_progress("j1", "not-progress-info")
        assert strip.job_label.text() == "Working..."

        strip._on_job_progress(
            "j1",
            ProgressInfo("data\\a.ini", 50, 100, 50, 100),
        )
        assert strip.progress_bar.maximum() == 100
        assert strip.progress_bar.value() == 50
        assert strip.job_label.text() == "data\\a.ini"

        # Zero total size switches back to busy pulse and keeps existing label.
        strip._on_job_progress("j1", ProgressInfo("", 0, 0, 0, 0))
        assert strip.progress_bar.maximum() == 0
        assert strip.job_label.text() == "data\\a.ini"

        strip._on_job_cancelled("j1", "Cancelled by user.")
        assert logs[-1] == ("Cancelled by user.", "WARNING")
        assert statuses[-1] == ("Cancelled by user.", 4_000)

        # Clicking Cancel with no active jobs emits no extra log or status.
        prior_log_count = len(logs)
        strip.cancel_button.click()
        assert len(logs) == prior_log_count

        # Clicking Cancel with active jobs logs warning and updates status bar.
        monkeypatch.setattr(manager, "cancel_all", lambda: 2)
        strip.cancel_button.click()
        assert logs[-1] == (
            "Cancellation requested for 2 active operation(s).",
            "WARNING",
        )
        assert statuses[-1] == ("Cancelling...", 3_000)

        strip._on_active_count_changed(0)
        assert strip.is_busy is False
        assert strip.job_label.text() == ""
        assert strip.progress_bar.maximum() == 100
        assert strip.progress_bar.value() == 0
    finally:
        manager.shutdown()
