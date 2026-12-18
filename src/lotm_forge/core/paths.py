"""
@file src/lotm_forge/core/paths.py
@brief Unified OS filesystem path helpers and EA BIG4 virtual path normalization.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

from .errors import ArchiveIOError, ForgeError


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


def read_bounded_disk_bytes(
    file_path: str | os.PathLike[str],
    max_bytes: int,
    *,
    kind_label: str,
    security_error_cls: type[ForgeError],
    io_error_cls: type[ForgeError],
    translate_os_error: Callable[[OSError, str], NoReturn],
) -> bytes:
    """
    Open `file_path` once, enforce `max_bytes` via `os.fstat`, and read payload.

    Parameters
    ----------
    file_path : str | os.PathLike[str]
        Candidate regular file on disk.
    max_bytes : int
        Maximum permitted byte size before raising `security_error_cls`.
    kind_label : str
        Human-readable document kind label for diagnostic messages.
    security_error_cls : type[ForgeError]
        Security exception raised when the file exceeds `max_bytes`.
    io_error_cls : type[ForgeError]
        I/O exception raised when `file_path` is absent or not a regular file.
    translate_os_error : Callable[[OSError, str], NoReturn]
        Domain error translator invoked on unexpected `OSError` failures.

    Returns
    -------
    bytes
        Raw file bytes up to `max_bytes`.
    """
    path = Path(file_path)
    try:
        with path.open("rb") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise io_error_cls(
                    f"{kind_label} file not found: '{path}'.",
                    str(path),
                )
            if st.st_size > max_bytes:
                raise security_error_cls(
                    f"File '{path.name}' ({st.st_size:,} bytes) exceeds maximum "
                    f"allowed {kind_label} size ({max_bytes:,} bytes).",
                    str(path),
                )
            data = handle.read(max_bytes + 1)
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise io_error_cls(
            f"{kind_label} file not found: '{path}'.",
            str(exc),
        ) from exc
    except PermissionError as exc:
        is_directory = False
        with contextlib.suppress(OSError):
            is_directory = path.is_dir()
        if is_directory:
            raise io_error_cls(
                f"{kind_label} file not found: '{path}'.",
                str(exc),
            ) from exc
        translate_os_error(exc, f"read '{path.name}'")
    except OSError as exc:
        translate_os_error(exc, f"read '{path.name}'")

    if len(data) > max_bytes:
        raise security_error_cls(
            f"File '{path.name}' exceeds maximum allowed "
            f"{kind_label} size ({max_bytes:,} bytes).",
            str(path),
        )
    return data


__all__ = [
    "is_path_inside",
    "is_same_or_nested_path",
    "normalize_path_key",
    "normalize_virtual_path",
    "normalized_path_parts",
    "read_bounded_disk_bytes",
    "resolve_path",
]
