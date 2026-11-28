"""
@file tests/test_entry_point.py
@brief Unit tests for CLI startup parsing and logging configuration.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import faulthandler
import logging
import sys
from pathlib import Path

import pytest

import lotm_forge.__main__ as main_module
from lotm_forge.__main__ import _build_arg_parser, _configure_logging, main


def test_arg_parser_parses_debug_and_archives() -> None:
    parser = _build_arg_parser()
    args = parser.parse_args(["--debug", "a.big", "b.big"])
    assert args.debug is True
    assert args.archives == [Path("a.big"), Path("b.big")]


def test_configure_logging_creates_log_and_crash_files(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    pkg_logger = logging.getLogger("lotm_forge")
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


def test_main_runs_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    launched: list[list[Path]] = []

    def fake_launch(initial_archives: list[Path]) -> int:
        launched.append(initial_archives)
        return 0

    monkeypatch.setattr(main_module, "_launch_gui", fake_launch)
    pkg_logger = logging.getLogger("lotm_forge")
    try:
        exit_code = main(["mod.big"])
        assert exit_code == 0
        assert launched == [[Path("mod.big")]]
    finally:
        for handler in list(pkg_logger.handlers):
            pkg_logger.removeHandler(handler)
            handler.close()
