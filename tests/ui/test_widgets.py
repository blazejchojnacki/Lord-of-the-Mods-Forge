"""
@file tests/ui/test_widgets.py
@brief pytest-qt tests for OutputLogDock, WelcomeView, JobStatusStrip, TasksDock.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import threading

import pytest
from pytestqt.qtbot import QtBot

from lotm_forge.core.session import ProgressInfo
from lotm_forge.ui.widgets import (
    JobStatusStrip,
    OutputLogDock,
    TasksDock,
    WelcomeView,
)
from lotm_forge.workers.job_manager import (
    BaseJob,
    CancelToken,
    JobCategory,
    JobHandle,
    JobManager,
    JobSignals,
)


class _BlockingTestJob(BaseJob):
    """Worker job holding execution until released or cancelled."""

    def __init__(
        self,
        description: str,
        started: threading.Event,
        release: threading.Event,
        *,
        category: JobCategory = JobCategory.USER,
    ) -> None:
        super().__init__(description, category=category)
        self._started = started
        self._release = release

    def execute(self) -> str:
        self._started.set()
        while not self._release.is_set() and not self.cancel_token.is_cancelled:
            self._release.wait(timeout=0.01)
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return "ok"


def _make_handle(
    job_id: str,
    description: str,
    *,
    category: JobCategory = JobCategory.USER,
) -> JobHandle:
    """Create a standalone JobHandle for deterministic widget slot testing."""
    return JobHandle(
        job_id=job_id,
        description=description,
        signals=JobSignals(),
        cancel_token=CancelToken(),
        category=category,
    )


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
    overlaid: list[bool] = []
    compared: list[bool] = []
    packed: list[bool] = []
    view.open_archive_requested.connect(lambda: opened.append(True))
    view.open_overlay_requested.connect(lambda: overlaid.append(True))
    view.compare_archives_requested.connect(lambda: compared.append(True))
    view.pack_directory_requested.connect(lambda: packed.append(True))

    view.open_button.click()
    view.overlay_button.click()
    view.compare_button.click()
    view.pack_button.click()

    assert opened == [True]
    assert overlaid == [True]
    assert compared == [True]
    assert packed == [True]


def test_job_status_strip_single_multi_and_background_filtering(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    manager = JobManager(max_threads=1)
    strip = JobStatusStrip(manager)
    qtbot.addWidget(strip)

    logs: list[tuple[str, str]] = []
    statuses: list[tuple[str, int]] = []
    toggles: list[bool] = []
    strip.log_message.connect(lambda msg, lvl: logs.append((msg, lvl)))
    strip.status_message.connect(lambda msg, ms: statuses.append((msg, ms)))
    strip.tasks_toggle_requested.connect(lambda: toggles.append(True))

    try:
        assert strip.is_busy is False

        # Non-JobHandle payloads and BACKGROUND jobs are ignored completely.
        strip._on_job_submitted("not-a-handle")
        bg_handle = _make_handle("bg1", "preview", category=JobCategory.BACKGROUND)
        strip._on_job_submitted(bg_handle)
        strip._on_job_started("bg1", "preview")
        strip._on_job_progress("bg1", ProgressInfo("a.ini", 50, 100, 50, 100))
        strip._on_job_cancelled("bg1", "Cancelled preview.")
        strip._on_job_finished("bg1")
        assert strip.is_busy is False
        assert logs == []

        # Single USER job shows description, entry progress, and busy fallback.
        j1 = _make_handle("j1", "extracting")
        strip._on_job_submitted(j1)
        assert strip.is_busy is True
        assert strip.job_label.text() == "Working: extracting"
        assert strip.progress_bar.maximum() == 0
        assert strip.tasks_button.text() == "Tasks"
        assert strip.cancel_button.text() == "Cancel"

        strip._on_job_started("j1", "")
        assert strip.job_label.text() == "Working..."

        strip._on_job_progress("j1", "not-progress-info")
        assert strip.job_label.text() == "Working..."

        strip._on_job_progress(
            "j1",
            ProgressInfo("data\\a.ini", 50, 100, 50, 100),
        )
        assert strip.progress_bar.maximum() == 100
        assert strip.progress_bar.value() == 50
        assert strip.job_label.text() == "data\\a.ini"

        # Zero total size switches back to busy pulse while keeping entry text.
        strip._on_job_progress("j1", ProgressInfo("", 0, 0, 0, 0))
        assert strip.progress_bar.maximum() == 0
        assert strip.job_label.text() == "data\\a.ini"

        # Adding a second USER job switches strip to aggregate multi-job mode.
        j2 = _make_handle("j2", "packing")
        strip._on_job_submitted(j2)
        assert strip.job_label.text() == "2 operations running"
        assert strip.tasks_button.text() == "Tasks (2)"
        assert strip.cancel_button.text() == "Cancel All"
        assert strip.progress_bar.maximum() == 0

        # Once all active USER jobs report determinate progress, show average.
        strip._on_job_progress("j1", ProgressInfo("a.ini", 40, 100, 40, 100))
        strip._on_job_progress("j2", ProgressInfo("b.ini", 80, 100, 80, 100))
        assert strip.progress_bar.maximum() == 100
        assert strip.progress_bar.value() == 60

        strip._on_job_cancelled("j1", "Cancelled by user.")
        assert logs[-1] == ("Cancelled by user.", "WARNING")
        assert statuses[-1] == ("Cancelled by user.", 4_000)

        # Tasks button emits toggle signal.
        strip.tasks_button.click()
        assert toggles == [True]

        # Clicking Cancel with no live jobs in manager emits nothing.
        prior_log_count = len(logs)
        strip.cancel_button.click()
        assert len(logs) == prior_log_count

        # Clicking Cancel cancels USER jobs only and logs warning.
        cancel_categories: list[JobCategory | None] = []

        def fake_cancel_all(*, category: JobCategory | None = None) -> int:
            cancel_categories.append(category)
            return 2

        monkeypatch.setattr(manager, "cancel_all", fake_cancel_all)
        strip.cancel_button.click()
        assert cancel_categories == [JobCategory.USER]
        assert logs[-1] == (
            "Cancellation requested for 2 active operation(s).",
            "WARNING",
        )
        assert statuses[-1] == ("Cancelling...", 3_000)

        # Finishing both jobs returns the strip to idle hidden state.
        strip._on_job_finished("j1")
        assert strip.is_busy is True
        assert strip.tasks_button.text() == "Tasks"
        strip._on_job_finished("j2")
        assert strip.is_busy is False
        assert strip.job_label.text() == ""
        assert strip.progress_bar.maximum() == 100
        assert strip.progress_bar.value() == 0
    finally:
        manager.shutdown()


def test_job_status_strip_and_tasks_dock_pick_up_preexisting_jobs(
    qtbot: QtBot,
) -> None:
    manager = JobManager(max_threads=2)
    user_started = threading.Event()
    user_release = threading.Event()
    bg_started = threading.Event()
    bg_release = threading.Event()

    try:
        user_handle = manager.submit(
            _BlockingTestJob(
                "extract mod.big",
                user_started,
                user_release,
                category=JobCategory.USER,
            ),
        )
        manager.submit(
            _BlockingTestJob(
                "preview weapon.ini",
                bg_started,
                bg_release,
                category=JobCategory.BACKGROUND,
            ),
        )
        assert user_started.wait(timeout=5.0)
        assert bg_started.wait(timeout=5.0)

        strip = JobStatusStrip(manager)
        dock = TasksDock(manager)
        qtbot.addWidget(strip)
        qtbot.addWidget(dock)

        assert strip.is_busy is True
        assert "extract mod.big" in strip.job_label.text()
        assert dock.task_count == 1
        assert dock.active_task_ids == [user_handle.job_id]
        assert dock.is_empty_label_visible is False
        assert dock.cancel_all_button.isEnabled() is True

        user_release.set()
        bg_release.set()
        qtbot.waitUntil(
            lambda: not strip.is_busy and dock.task_count == 0,
            timeout=5_000,
        )
        assert dock.is_empty_label_visible is True
        assert dock.cancel_all_button.isEnabled() is False
    finally:
        user_release.set()
        bg_release.set()
        manager.shutdown()


def test_tasks_dock_rows_progress_per_task_cancel_and_cancel_all(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    manager = JobManager(max_threads=2)
    dock = TasksDock(manager)
    qtbot.addWidget(dock)

    logs: list[tuple[str, str]] = []
    statuses: list[tuple[str, int]] = []
    dock.log_message.connect(lambda msg, lvl: logs.append((msg, lvl)))
    dock.status_message.connect(lambda msg, ms: statuses.append((msg, ms)))

    started_1 = threading.Event()
    release_1 = threading.Event()
    started_2 = threading.Event()
    release_2 = threading.Event()

    try:
        assert dock.windowTitle() == "Background Tasks"
        assert dock.objectName() == "tasksDock"
        assert dock.task_count == 0
        assert dock.is_empty_label_visible is True
        assert dock.task_row_progress("missing") is None
        assert dock.cancel_task("missing") is False

        # Non-JobHandle and BACKGROUND submissions are ignored.
        dock._on_job_submitted("ignored")
        dock._on_job_submitted(
            _make_handle("bg", "preview", category=JobCategory.BACKGROUND),
        )
        assert dock.task_count == 0

        # Untracked lifecycle updates are safe no-ops.
        dock._on_job_started("missing", "desc")
        dock._on_job_progress("missing", ProgressInfo("a.ini", 1, 2, 1, 2))
        dock._on_job_cancelled("missing", "stopped")
        dock._on_job_finished("missing")

        # Manual row checks for empty description, progress transitions, duplicate add.
        dock._add_row("manual", "")
        dock._add_row("manual", "duplicate ignored")
        assert dock.task_count == 1
        row = dock._rows["manual"]
        assert row.title_text == "Running operation..."
        assert row.detail_text == "Starting..."

        dock._on_job_started("manual", "")
        assert row.title_text == "Running operation..."
        dock._on_job_started("manual", "packing mod")
        assert row.title_text == "packing mod"

        dock._on_job_progress("manual", "not-progress")
        assert dock.task_row_progress("manual") == (0, 0, -1)

        dock._on_job_progress("manual", ProgressInfo("data\\a.ini", 30, 100, 30, 100))
        assert dock.task_row_progress("manual") == (0, 100, 30)
        assert row.detail_text == "data\\a.ini"

        dock._on_job_progress("manual", ProgressInfo("", 0, 0, 0, 0))
        assert dock.task_row_progress("manual") == (0, 0, -1)
        assert row.detail_text == "data\\a.ini"

        dock._on_job_cancelled("manual", "")
        assert row.detail_text == "Cancelled."
        assert row.cancel_button.isEnabled() is False

        # Cancel All with zero live jobs in manager does not log.
        prior_logs = len(logs)
        dock._on_cancel_all_clicked()
        assert len(logs) == prior_logs

        dock._on_job_finished("manual")
        assert dock.task_count == 0

        # Submit two live USER jobs, cancel job 1 via row button, cancel job 2 via All.
        h1 = manager.submit(_BlockingTestJob("extract one", started_1, release_1))
        h2 = manager.submit(_BlockingTestJob("pack two", started_2, release_2))
        assert started_1.wait(timeout=5.0)
        assert started_2.wait(timeout=5.0)
        assert dock.task_count == 2

        dock._rows[h1.job_id].cancel_button.click()
        assert h1.is_cancelled is True
        assert h2.is_cancelled is False
        assert any("extract one" in msg for msg, _lvl in logs)

        qtbot.waitUntil(lambda: dock.task_count == 1, timeout=5_000)
        assert dock.active_task_ids == [h2.job_id]

        dock.cancel_all_button.click()
        assert h2.is_cancelled is True
        assert any("1 active operation(s)" in msg for msg, _lvl in logs)

        qtbot.waitUntil(lambda: dock.task_count == 0, timeout=5_000)
        assert dock.is_empty_label_visible is True

        # Cancel untracked job when manager reports True logs job_id fallback.
        def cancel_fn(_jid: str) -> bool:
            return True

        monkeypatch.setattr(manager, "cancel_job", cancel_fn)
        assert dock.cancel_task("ghost-id") is True
        assert any("ghost-id" in msg for msg, _lvl in logs)
    finally:
        release_1.set()
        release_2.set()
        manager.shutdown()
