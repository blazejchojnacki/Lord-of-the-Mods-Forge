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

from .errors import ArchiveIOError, ArchiveSecurityError

_WINDOWS_RESERVED_DEVICES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    },
)
_RESERVED_STAGING_PREFIX = ".lotm-forge-"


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


def validate_extract_target(
    output_dir: str | os.PathLike[str],
    virtual_path: str,
) -> Path:
    """
    Validate and resolve an untrusted archive virtual path beneath `output_dir`.

    Rejects Zip-Slip traversal, absolute/UNC paths, drive prefixes, NTFS
    Alternate Data Streams, Windows reserved device names, trailing dots/spaces,
    reserved staging prefixes, and symlinked destination ancestors.

    Parameters
    ----------
    output_dir : str | os.PathLike[str]
        Root extraction directory on disk.
    virtual_path : str
        Raw virtual path stored inside a BIG4 archive or overlay.

    Returns
    -------
    pathlib.Path
        Safe destination file path strictly inside resolved `output_dir`.

    Raises
    ------
    ArchiveSecurityError
        If `virtual_path` violates path containment or Windows/NTFS safety rules.
    ArchiveIOError
        If `output_dir` cannot be resolved by the operating system.
    """
    if not virtual_path or not virtual_path.strip():
        raise ArchiveSecurityError(
            "Archive entry has an empty virtual path.",
            repr(virtual_path),
        )
    if "\x00" in virtual_path:
        raise ArchiveSecurityError(
            "Archive entry path contains a NUL byte.",
            repr(virtual_path),
        )
    if ":" in virtual_path:
        raise ArchiveSecurityError(
            "Archive entry path contains a drive prefix or NTFS stream.",
            virtual_path,
        )

    normalized = virtual_path.replace("/", "\\")
    if normalized.startswith("\\"):
        raise ArchiveSecurityError(
            "Archive entry path cannot be absolute or UNC-rooted.",
            virtual_path,
        )

    segments = normalized.split("\\")
    if any(not segment for segment in segments):
        raise ArchiveSecurityError(
            "Archive entry path contains empty path segments.",
            virtual_path,
        )

    for segment in segments:
        if segment in (".", ".."):
            raise ArchiveSecurityError(
                "Archive entry path attempts directory traversal.",
                virtual_path,
            )
        if segment[-1] in (" ", "."):
            raise ArchiveSecurityError(
                "Archive entry path ends with a trailing dot or space.",
                virtual_path,
            )
        lowered = segment.lower()
        stem = lowered.split(".", maxsplit=1)[0]
        if stem in _WINDOWS_RESERVED_DEVICES:
            raise ArchiveSecurityError(
                "Archive entry path uses a reserved Windows device name.",
                virtual_path,
            )
        if lowered.startswith(_RESERVED_STAGING_PREFIX):
            raise ArchiveSecurityError(
                "Archive entry path uses a reserved staging prefix.",
                virtual_path,
            )

    output_root = resolve_path(output_dir)
    if output_root.is_symlink():
        raise ArchiveSecurityError(
            "Extraction destination cannot be a symbolic link.",
            str(output_root),
        )

    current = output_root
    for segment in segments:
        current = current / segment
        if current.is_symlink():
            raise ArchiveSecurityError(
                "Extraction target traverses or hits a symbolic link.",
                str(current),
            )

    resolved_target = resolve_path(current)
    root_parts = normalized_path_parts(output_root)
    target_parts = normalized_path_parts(resolved_target)
    if (
        not is_same_or_nested_path(target_parts, root_parts)
        or target_parts == root_parts
    ):
        raise ArchiveSecurityError(
            "Extraction target escapes the destination directory.",
            virtual_path,
        )

    return resolved_target


__all__ = [
    "is_path_inside",
    "is_same_or_nested_path",
    "normalize_path_key",
    "normalize_virtual_path",
    "normalized_path_parts",
    "resolve_path",
    "validate_extract_target",
]
