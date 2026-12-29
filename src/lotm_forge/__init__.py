"""
@file src/lotm_forge/__init__.py
@brief Top-level package metadata for Lord of the Mods Forge.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import tomllib
from pathlib import Path

APP_NAME = "Lord of the Mods Forge"
APP_SHORT_NAME = "lotm-forge"


def _resolve_version() -> str:
    """Resolve the package version from `pyproject.toml` or installed metadata."""
    pyproject_path = Path(__file__).resolve().parent.parent.parent / "pyproject.toml"
    with contextlib.suppress(OSError, tomllib.TOMLDecodeError):
        if pyproject_path.is_file():
            with pyproject_path.open("rb") as handle:
                project = tomllib.load(handle).get("project", {})
            if isinstance(project, dict) and project.get("name") == APP_SHORT_NAME:
                raw_version = project.get("version")
                if isinstance(raw_version, str):
                    return raw_version
    return importlib.metadata.version(APP_SHORT_NAME)


__version__ = _resolve_version()

__all__ = [
    "APP_NAME",
    "APP_SHORT_NAME",
    "__version__",
]
