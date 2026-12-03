"""
@file src/lotm_forge/core/paths.py
@brief Unified OS filesystem path helpers and EA BIG4 virtual path normalization.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from pathlib import Path

from .errors import ArchiveIOError


def resolve_path(path: str | os.PathLike[str]) -> Path:
    """
    Resolve an OS filesystem path or raise `ArchiveIOError` on OS failure.

    Parameters
    ----------
    path : str | os.PathLike[str]
        Filesystem path to resolve.

    Returns
    -------
    pathlib.Path
        Resolved absolute path.

    Raises
    ------
    ArchiveIOError
        If `Path.resolve()` fails with an `OSError`.
    """
    raw = Path(path)
    try:
        return raw.resolve()
    except OSError as exc:
        raise ArchiveIOError(
            f"Unable to resolve path '{raw}'.",
            str(exc),
        ) from exc


def normalize_path_key(path: str | os.PathLike[str]) -> str:
    """
    Return a platform case-normalized resolved key for deduplicating OS paths.

    Parameters
    ----------
    path : str | os.PathLike[str]
        Filesystem path to normalize.

    Returns
    -------
    str
        Platform-normalized absolute path string.

    Raises
    ------
    ArchiveIOError
        If `path` cannot be resolved by the operating system.
    """
    return os.path.normcase(str(resolve_path(path)))


def normalized_path_parts(resolved: Path) -> tuple[str, ...]:
    """
    Return platform case-normalized path components for safe prefix comparisons.

    Parameters
    ----------
    resolved : pathlib.Path
        Already-resolved filesystem path.

    Returns
    -------
    tuple[str, ...]
        Normalized path component tuple.
    """
    return Path(os.path.normcase(str(resolved))).parts


def is_same_or_nested_path(
    candidate: tuple[str, ...],
    ancestor: tuple[str, ...],
) -> bool:
    """
    Return whether `candidate` equals `ancestor` or lies strictly inside it.

    Parameters
    ----------
    candidate : tuple[str, ...]
        Normalized path parts of the candidate path.
    ancestor : tuple[str, ...]
        Normalized path parts of the potential ancestor path.

    Returns
    -------
    bool
        ``True`` if `candidate` matches or is nested beneath `ancestor`.
    """
    return len(candidate) >= len(ancestor) and candidate[: len(ancestor)] == ancestor


def is_path_inside(
    child: str | os.PathLike[str],
    parent: str | os.PathLike[str],
) -> bool:
    """
    Return whether OS path `child` equals `parent` or resides inside it.

    Parameters
    ----------
    child : str | os.PathLike[str]
        Candidate child path.
    parent : str | os.PathLike[str]
        Potential ancestor directory path.

    Returns
    -------
    bool
        ``True`` if resolved `child` is identical to or inside resolved `parent`.

    Raises
    ------
    ArchiveIOError
        If either path cannot be resolved by the operating system.
    """
    child_parts = normalized_path_parts(resolve_path(child))
    parent_parts = normalized_path_parts(resolve_path(parent))
    return is_same_or_nested_path(child_parts, parent_parts)


def normalize_virtual_path(raw_path: str) -> tuple[str, ...]:
    """
    Split an EA BIG4 archive virtual path into non-empty path segments.

    Normalizes forward slashes to EA BIG4 backslashes and drops empty segments
    from leading, trailing, or repeated separators without touching the host OS
    filesystem.

    Parameters
    ----------
    raw_path : str
        Virtual entry path from an archive index.

    Returns
    -------
    tuple[str, ...]
        Ordered non-empty path segments.

    Examples
    --------
    >>> normalize_virtual_path("data/ini\\\\weapon.ini")
    ('data', 'ini', 'weapon.ini')
    """
    normalized = raw_path.replace("/", "\\")
    return tuple(segment for segment in normalized.split("\\") if segment)


__all__ = [
    "is_path_inside",
    "is_same_or_nested_path",
    "normalize_path_key",
    "normalize_virtual_path",
    "normalized_path_parts",
    "resolve_path",
]
