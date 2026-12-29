"""
@file src/lotm_forge/__main__.py
@brief Process entry point, rotating log setup, and native crash diagnostics.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import argparse
import contextlib
import faulthandler
import logging
import sys
from collections.abc import Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TextIO

from lotm_forge import APP_NAME, APP_SHORT_NAME, __version__
from lotm_forge.core.settings import get_logs_dir

_LOG_MAX_BYTES = 2 * 1024 * 1024
_LOG_BACKUP_COUNT = 3

logger = logging.getLogger("lotm_forge")


def _build_arg_parser() -> argparse.ArgumentParser:
    """Create the startup command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog=APP_SHORT_NAME,
        description=f"{APP_NAME} — BFME modding workbench powered by lotm.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"{APP_NAME} {__version__}",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    parser.add_argument(
        "--workspace",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help=("Open a loose-file mod workspace directory on startup (repeatable)."),
    )
    parser.add_argument(
        "--overlay",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help=(
            "Mount all .big archives in DIR as a SAGE overlay on startup (repeatable)."
        ),
    )
    parser.add_argument(
        "--diff",
        nargs=2,
        action="append",
        type=Path,
        default=[],
        metavar=("BASE", "TARGET"),
        help="Compare BASE and TARGET .big archives on startup (repeatable).",
    )
    parser.add_argument(
        "archives",
        nargs="*",
        type=Path,
        help=(
            "Optional .big archive or .ini/.inc/.str config file paths to open "
            "on startup."
        ),
    )
    return parser


def _configure_logging(logs_dir: Path, *, debug: bool) -> TextIO | None:
    """Configure rotating file logging and faulthandler diagnostics."""
    pkg_logger = logging.getLogger("lotm_forge")
    pkg_logger.setLevel(logging.DEBUG if debug else logging.INFO)
    pkg_logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    crash_stream: TextIO | None = None
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            logs_dir / f"{APP_SHORT_NAME}.log",
            maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        pkg_logger.addHandler(file_handler)

        crash_stream = (logs_dir / "crash.log").open("a", encoding="utf-8")
        faulthandler.enable(file=crash_stream, all_threads=True)
    except OSError:
        crash_stream = None

    # GUI entry points on Windows (pythonw / windowed Nuitka) may have stderr=None.
    if sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        pkg_logger.addHandler(stream_handler)

    return crash_stream


def _launch_gui(
    initial_archives: list[Path],
    *,
    initial_workspaces: Sequence[Path] = (),
    initial_overlays: Sequence[Path] = (),
    initial_diffs: Sequence[tuple[Path, Path]] = (),
) -> int:
    """Lazily import and run the PySide6 desktop application."""
    from lotm_forge.app import run_app

    logger.info(
        "Launching %s %s (archives: %d, workspaces: %d, overlays: %d, diffs: %d).",
        APP_NAME,
        __version__,
        len(initial_archives),
        len(initial_workspaces),
        len(initial_overlays),
        len(initial_diffs),
    )
    return run_app(
        initial_archives,
        initial_workspaces=initial_workspaces,
        initial_overlays=initial_overlays,
        initial_diffs=initial_diffs,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """
    Run the Lord of the Mods Forge application entry point.

    Parameters
    ----------
    argv : Sequence[str] | None, default=None
        Optional CLI arguments (defaults to ``sys.argv[1:]`` when ``None``).

    Returns
    -------
    int
        Process exit code (``0`` on clean exit).
    """
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    was_fault_enabled = faulthandler.is_enabled()
    crash_stream = _configure_logging(get_logs_dir(), debug=args.debug)
    diff_pairs = [(pair[0], pair[1]) for pair in args.diff]
    try:
        return _launch_gui(
            args.archives,
            initial_workspaces=args.workspace,
            initial_overlays=args.overlay,
            initial_diffs=diff_pairs,
        )
    finally:
        if crash_stream is not None:
            faulthandler.disable()
            crash_stream.close()
            if was_fault_enabled and sys.stderr is not None:
                with contextlib.suppress(OSError, ValueError):
                    faulthandler.enable(file=sys.stderr, all_threads=True)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
