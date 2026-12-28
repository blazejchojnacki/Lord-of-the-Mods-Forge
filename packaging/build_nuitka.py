"""
@file packaging/build_nuitka.py
@brief Repeatable standalone Windows build script powered by Nuitka and MSVC.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TextIO

from lotm_forge import APP_NAME, APP_SHORT_NAME, __version__

type BuildMode = Literal["standalone", "onefile"]
type ConsoleMode = Literal["disable", "attach", "force"]
type CompilerChoice = Literal["msvc", "auto", "mingw64"]

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENTRY_POINT = Path(__file__).resolve().parent / "entry_point.py"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "dist" / "nuitka"
DEFAULT_ICON_PATH = (
    REPO_ROOT / "src" / "lotm_forge" / "ui" / "resources" / "icons" / "icon.ico"
)
DEFAULT_COMPANY_NAME = "Błażej Chojnacki"
DEFAULT_FILE_DESCRIPTION = (
    "Desktop modding workbench for EA Battle for Middle-earth BIG4 archives, "
    "INI/INC/STR editors, and cross-file workspace diagnostics"
)
DEFAULT_COPYRIGHT = (
    "Copyright (c) 2026 Błażej Chojnacki. Licensed under GPL-3.0-or-later."
)


@dataclass(frozen=True, slots=True)
class BuildConfig:
    """
    Configuration governing a single Nuitka desktop build invocation.

    Attributes
    ----------
    entry_point : pathlib.Path
        Launcher script compiled as the Nuitka main program.
    output_dir : pathlib.Path
        Directory receiving Nuitka build artifacts and distributions.
    output_filename : str
        Name of the produced executable binary.
    mode : BuildMode
        Nuitka distribution mode (``"standalone"`` or ``"onefile"``).
    console_mode : ConsoleMode
        Windows console attachment policy (``"disable"``, ``"attach"``, ``"force"``).
    compiler : CompilerChoice
        C compiler selector (``"msvc"``, ``"auto"``, or ``"mingw64"``).
    icon_path : pathlib.Path | None
        Optional ``.ico`` file embedded as the Windows executable icon.
    jobs : int | None
        Optional parallel C compiler job count.
    clean : bool
        If ``True``, deletes `output_dir` before invoking Nuitka.
    remove_build : bool
        If ``True``, removes Nuitka's intermediate `.build` directory on success.
    create_zip : bool
        If ``True``, packages standalone output into a portable `.zip` archive.
    dry_run : bool
        If ``True``, prints the resolved Nuitka command without executing it.
    python_exe : str
        Python interpreter used to invoke ``-m nuitka``.
    target_platform : str
        Target ``sys.platform`` identifier (defaults to current platform).
    company_name : str
        Windows version-info company metadata.
    file_description : str
        Windows version-info file description metadata.
    copyright_notice : str
        Windows version-info legal copyright metadata.
    """

    entry_point: Path = DEFAULT_ENTRY_POINT
    output_dir: Path = DEFAULT_OUTPUT_DIR
    output_filename: str = f"{APP_SHORT_NAME}.exe"
    mode: BuildMode = "standalone"
    console_mode: ConsoleMode = "disable"
    compiler: CompilerChoice = "msvc"
    icon_path: Path | None = None
    jobs: int | None = None
    clean: bool = False
    remove_build: bool = False
    create_zip: bool = False
    dry_run: bool = False
    python_exe: str = sys.executable
    target_platform: str = sys.platform
    company_name: str = DEFAULT_COMPANY_NAME
    file_description: str = DEFAULT_FILE_DESCRIPTION
    copyright_notice: str = DEFAULT_COPYRIGHT


def parse_numeric_version(version: str) -> str:
    """
    Convert a semantic or PEP 440 version into a 4-part Windows numeric string.

    Parameters
    ----------
    version : str
        Package version string (e.g., ``"0.1.0"`` or ``"0.2.0rc1"``).

    Returns
    -------
    str
        Four-component numeric version string (e.g., ``"0.1.0.0"``).

    Raises
    ------
    ValueError
        If `version` does not begin with a numeric release component.
    """
    match = re.match(r"^\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?", version)
    if match is None:
        raise ValueError(
            f"Version '{version}' does not start with a numeric release.",
        )
    parts = [group if group is not None else "0" for group in match.groups()]
    return ".".join(parts)


def resolve_icon_path(explicit_icon: Path | None) -> Path | None:
    """
    Resolve the Windows executable icon path from CLI input or bundled default.

    Parameters
    ----------
    explicit_icon : pathlib.Path | None
        Explicit ``--icon`` path passed on the CLI, if any.

    Returns
    -------
    pathlib.Path | None
        Resolved icon path, or ``None`` if no explicit or bundled icon exists.
    """
    if explicit_icon is not None:
        return explicit_icon.resolve()
    if DEFAULT_ICON_PATH.is_file():
        return DEFAULT_ICON_PATH
    return None


def verify_environment(config: BuildConfig) -> list[str]:
    """
    Validate required packages and input files before launching Nuitka.

    Parameters
    ----------
    config : BuildConfig
        Build configuration to validate.

    Returns
    -------
    list[str]
        List of human-readable preflight errors (empty when ready to build).
    """
    errors: list[str] = []
    if not config.entry_point.is_file():
        errors.append(f"Entry point script not found: '{config.entry_point}'.")
    if config.icon_path is not None and not config.icon_path.is_file():
        errors.append(f"Icon file not found: '{config.icon_path}'.")
    if config.jobs is not None and config.jobs < 1:
        errors.append("--jobs must be at least 1.")

    required_modules = (
        ("nuitka", 'Install build extras via: pip install -e ".[build]"'),
        ("PySide6", "Install PySide6-Essentials in the active environment."),
        ("lotm", "Install lord-of-the-mods in the active environment."),
        ("lotm_forge", 'Install package via: pip install -e "."'),
    )
    for module_name, hint in required_modules:
        if importlib.util.find_spec(module_name) is None:
            errors.append(f"Missing Python module '{module_name}'. {hint}")
    return errors


def build_nuitka_command(config: BuildConfig) -> list[str]:
    """
    Build the full `python -m nuitka` command line for `config`.

    Parameters
    ----------
    config : BuildConfig
        Validated Nuitka build configuration.

    Returns
    -------
    list[str]
        Subprocess argument vector ready for `subprocess.run`.
    """
    numeric_version = parse_numeric_version(__version__)
    cmd: list[str] = [
        config.python_exe,
        "-m",
        "nuitka",
        f"--mode={config.mode}",
        "--enable-plugin=pyside6",
        "--include-package=lotm",
        "--include-package=lotm_forge",
        f"--include-distribution-metadata={APP_SHORT_NAME}",
        "--include-package-data=lotm_forge.ui.resources.themes:*.qss",
        "--include-package-data=lotm_forge.ui.resources.icons:*.ico",
        "--assume-yes-for-downloads",
        f"--output-dir={config.output_dir}",
        f"--output-filename={config.output_filename}",
        f"--company-name={config.company_name}",
        f"--product-name={APP_NAME}",
        f"--file-description={config.file_description}",
        f"--product-version={numeric_version}",
        f"--file-version={numeric_version}",
        f"--copyright={config.copyright_notice}",
    ]

    if config.target_platform == "win32":
        cmd.append(f"--windows-console-mode={config.console_mode}")
        if config.compiler == "msvc":
            cmd.append("--msvc=latest")
        elif config.compiler == "mingw64":
            cmd.append("--mingw64")
        if config.icon_path is not None:
            cmd.append(f"--windows-icon-from-ico={config.icon_path}")

    if config.jobs is not None:
        cmd.append(f"--jobs={config.jobs}")
    if config.remove_build:
        cmd.append("--remove-output")

    cmd.append(str(config.entry_point))
    return cmd


def _stage_dist_docs(dist_dir: Path, repo_root: Path) -> None:
    """Copy GPLv3 license, notices, and README alongside the standalone executable."""
    for filename in ("LICENSE", "README.md", "THIRD_PARTY_NOTICES.md"):
        source = repo_root / filename
        if source.is_file():
            shutil.copy2(source, dist_dir / filename)


def _create_release_zip(dist_dir: Path, zip_path: Path, archive_root: str) -> Path:
    """Archive a standalone distribution directory into a portable `.zip`."""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        zip_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for item in sorted(dist_dir.rglob("*")):
            if item.is_file():
                arcname = Path(archive_root) / item.relative_to(dist_dir)
                archive.write(item, arcname=arcname.as_posix())
    return zip_path


def _build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for the Nuitka build script."""
    parser = argparse.ArgumentParser(
        prog="build_nuitka",
        description=f"Build standalone Windows binaries for {APP_NAME} with Nuitka.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Output directory (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--mode",
        choices=("standalone", "onefile"),
        default="standalone",
        help="Nuitka distribution mode (default: standalone).",
    )
    parser.add_argument(
        "--console-mode",
        choices=("disable", "attach", "force"),
        default="disable",
        help="Windows console mode (default: disable).",
    )
    parser.add_argument(
        "--compiler",
        choices=("msvc", "auto", "mingw64"),
        default="msvc",
        help="Windows C compiler selection (default: msvc).",
    )
    parser.add_argument(
        "--icon",
        type=Path,
        default=None,
        help="Optional .ico file path embedded in the Windows executable.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help="Parallel C compilation jobs passed to Nuitka.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove the output directory before starting the build.",
    )
    parser.add_argument(
        "--remove-build",
        action="store_true",
        help="Remove Nuitka's intermediate .build directory after compilation.",
    )
    parser.add_argument(
        "--zip",
        action="store_true",
        dest="create_zip",
        help="Package standalone output into a portable .zip archive.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved Nuitka command and exit without building.",
    )
    return parser


def _print_safe(text: str, *, stream: TextIO | None = None) -> None:
    """Print a line safely even when the Windows console uses a legacy codepage."""
    target = sys.stdout if stream is None else stream
    try:
        print(text, file=target)
    except UnicodeEncodeError:
        encoding = getattr(target, "encoding", None) or "ascii"
        sanitized = text.encode(encoding, errors="backslashreplace").decode(encoding)
        print(sanitized, file=target)


def _resolve_build_env() -> dict[str, str]:
    """Ensure `src/` is visible on PYTHONPATH and UTF-8 I/O is enabled."""
    env = os.environ.copy()
    src_dir = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def run_build(config: BuildConfig) -> int:
    """
    Execute preflight checks, run Nuitka compilation, and stage artifacts.

    Parameters
    ----------
    config : BuildConfig
        Build configuration specifying mode, compiler, and output paths.

    Returns
    -------
    int
        Process exit code (``0`` on success, non-zero on failure).
    """
    errors = verify_environment(config)
    if errors:
        for err in errors:
            _print_safe(f"[ERROR] {err}", stream=sys.stderr)
        return 1

    cmd = build_nuitka_command(config)
    _print_safe("Nuitka command:")
    _print_safe(subprocess.list2cmdline(cmd))
    if config.dry_run:
        return 0

    if config.clean and config.output_dir.exists():
        _print_safe(f"Cleaning output directory: {config.output_dir}")
        shutil.rmtree(config.output_dir)

    config.output_dir.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=_resolve_build_env(),
        check=False,
    )
    if completed.returncode != 0:
        return completed.returncode

    if config.mode == "standalone":
        dist_dir = config.output_dir / f"{config.entry_point.stem}.dist"
        exe_path = dist_dir / config.output_filename
        if dist_dir.is_dir():
            _stage_dist_docs(dist_dir, REPO_ROOT)
        if exe_path.is_file():
            _print_safe(f"Built standalone executable: {exe_path}")
        if config.create_zip and dist_dir.is_dir():
            archive_root = f"{APP_SHORT_NAME}-{__version__}-win64"
            zip_path = config.output_dir.parent / f"{archive_root}.zip"
            _create_release_zip(dist_dir, zip_path, archive_root)
            _print_safe(f"Created release archive: {zip_path}")
    else:
        exe_path = config.output_dir / config.output_filename
        if exe_path.is_file():
            _print_safe(f"Built onefile executable: {exe_path}")

    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and run the Nuitka packaging build."""
    args = _build_arg_parser().parse_args(argv)
    config = BuildConfig(
        output_dir=args.output_dir.resolve(),
        mode=args.mode,
        console_mode=args.console_mode,
        compiler=args.compiler,
        icon_path=resolve_icon_path(args.icon),
        jobs=args.jobs,
        clean=args.clean,
        remove_build=args.remove_build,
        create_zip=args.create_zip,
        dry_run=args.dry_run,
    )
    return run_build(config)


if __name__ == "__main__":
    raise SystemExit(main())
