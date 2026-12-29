"""
@file tests/test_entry_point.py
@brief Unit tests for CLI startup parsing, logging setup, and GUI dispatch.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import faulthandler
import io
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

import lotm_forge.__main__ as main_module
import lotm_forge.app as app_module
from lotm_forge.__main__ import (
    _build_arg_parser,
    _configure_logging,
    _launch_gui,
    main,
)


def test_arg_parser_parses_debug_archives_overlays_and_diffs() -> None:
    parser = _build_arg_parser()
    args = parser.parse_args(
        [
            "--debug",
            "--workspace",
            "ws_one",
            "--workspace",
            "ws_two",
            "--overlay",
            "game_dir",
            "--overlay",
            "mod_dir",
            "--diff",
            "base.big",
            "target.big",
            "a.big",
            "b.big",
        ],
    )
    assert args.debug is True
    assert args.workspace == [Path("ws_one"), Path("ws_two")]
    assert args.overlay == [Path("game_dir"), Path("mod_dir")]
    assert args.diff == [[Path("base.big"), Path("target.big")]]
    assert args.archives == [Path("a.big"), Path("b.big")]


def test_configure_logging_creates_log_and_crash_files(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    pkg_logger = logging.getLogger("lotm_forge")
    was_fault_enabled = faulthandler.is_enabled()
    crash_stream = _configure_logging(logs_dir, debug=True)
    try:
        assert pkg_logger.level == logging.DEBUG
        assert crash_stream is not None
        assert (logs_dir / "lotm-forge.log").is_file()
        assert (logs_dir / "crash.log").is_file()
    finally:
        if crash_stream is not None:
            faulthandler.disable()
            crash_stream.close()
            if was_fault_enabled and sys.stderr is not None:
                faulthandler.enable(file=sys.stderr, all_threads=True)
        for handler in list(pkg_logger.handlers):
            pkg_logger.removeHandler(handler)
            handler.close()


def test_configure_logging_handles_oserror_and_missing_stderr(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    blocked_path = tmp_path / "not_a_dir"
    blocked_path.write_text("file blocking mkdir", encoding="utf-8")
    monkeypatch.setattr(sys, "stderr", None)

    pkg_logger = logging.getLogger("lotm_forge")
    crash_stream = _configure_logging(blocked_path / "logs", debug=False)
    try:
        assert crash_stream is None
        assert pkg_logger.level == logging.INFO
        assert pkg_logger.handlers == []
    finally:
        for handler in list(pkg_logger.handlers):
            pkg_logger.removeHandler(handler)
            handler.close()


def test_launch_gui_delegates_to_run_app(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[
        tuple[list[Path], list[Path], list[Path], list[tuple[Path, Path]]]
    ] = []

    def fake_run_app(
        initial_archives: Sequence[Path],
        *,
        initial_workspaces: Sequence[Path] = (),
        initial_overlays: Sequence[Path] = (),
        initial_diffs: Sequence[tuple[Path, Path]] = (),
    ) -> int:
        received.append(
            (
                list(initial_archives),
                list(initial_workspaces),
                list(initial_overlays),
                list(initial_diffs),
            ),
        )
        return 42

    monkeypatch.setattr(app_module, "run_app", fake_run_app)
    assert (
        _launch_gui(
            [Path("a.big"), Path("b.big")],
            initial_workspaces=[Path("ws_dir")],
            initial_overlays=[Path("mods")],
            initial_diffs=[(Path("old.big"), Path("new.big"))],
        )
        == 42
    )
    assert received == [
        (
            [Path("a.big"), Path("b.big")],
            [Path("ws_dir")],
            [Path("mods")],
            [(Path("old.big"), Path("new.big"))],
        ),
    ]


def test_main_runs_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    launched: list[
        tuple[list[Path], list[Path], list[Path], list[tuple[Path, Path]]]
    ] = []

    def fake_launch(
        initial_archives: Sequence[Path],
        *,
        initial_workspaces: Sequence[Path] = (),
        initial_overlays: Sequence[Path] = (),
        initial_diffs: Sequence[tuple[Path, Path]] = (),
    ) -> int:
        launched.append(
            (
                list(initial_archives),
                list(initial_workspaces),
                list(initial_overlays),
                list(initial_diffs),
            ),
        )
        return 0

    monkeypatch.setattr(main_module, "_launch_gui", fake_launch)
    pkg_logger = logging.getLogger("lotm_forge")
    initial_fault = faulthandler.is_enabled()
    try:
        # Restores pre-existing enabled faulthandler state on clean stderr.
        if not initial_fault and sys.stderr is not None:
            with contextlib.suppress(OSError, ValueError):
                faulthandler.enable(file=sys.stderr, all_threads=True)
        had_fault_before = faulthandler.is_enabled()
        exit_code = main(
            [
                "--workspace",
                "my_mod",
                "--overlay",
                "game",
                "--diff",
                "v1.big",
                "v2.big",
                "mod.big",
            ],
        )
        assert exit_code == 0
        assert launched == [
            (
                [Path("mod.big")],
                [Path("my_mod")],
                [Path("game")],
                [(Path("v1.big"), Path("v2.big"))],
            ),
        ]
        assert faulthandler.is_enabled() is had_fault_before

        # Keeps faulthandler disabled when it was disabled before main().
        faulthandler.disable()
        assert main([]) == 0
        assert faulthandler.is_enabled() is False

        # Non-FD stderr stream (e.g., StringIO) does not raise during restore.
        monkeypatch.setattr("lotm_forge.__main__.faulthandler.is_enabled", lambda: True)
        monkeypatch.setattr(sys, "stderr", io.StringIO())
        assert main([]) == 0
    finally:
        faulthandler.disable()
        if initial_fault and sys.stderr is not None:
            with contextlib.suppress(OSError, ValueError):
                faulthandler.enable(file=sys.stderr, all_threads=True)
        for handler in list(pkg_logger.handlers):
            pkg_logger.removeHandler(handler)
            handler.close()
