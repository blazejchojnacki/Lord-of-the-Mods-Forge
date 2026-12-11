"""
@file src/lotm_forge/core/errors.py
@brief Application-level error hierarchy and native lotm exception translation.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from typing import NoReturn

from lotm.big import (
    BigArchiveError,
    BigCancelledError,
    BigEntryNotFoundError,
    BigFormatError,
    BigSecurityError,
)


class ForgeError(Exception):
    """
    Base exception for all Lord of the Mods Forge application errors.

    Parameters
    ----------
    user_message : str
        Clear, actionable summary suitable for display in UI dialogs.
    detail : str, default=""
        Optional technical context recorded in logs and expandable error details.

    Attributes
    ----------
    user_message : str
        Human-readable summary message.
    detail : str
        Technical diagnostic string, if available.
    """

    def __init__(self, user_message: str, detail: str = "") -> None:
        self.user_message = user_message
        self.detail = detail
        full_message = f"{user_message}: {detail}" if detail else user_message
        super().__init__(full_message)


class OperationCancelledError(ForgeError):
    """
    Raised when a long-running operation is cooperatively cancelled by the user.

    Parameters
    ----------
    user_message : str, default="Operation cancelled."
        Cancellation summary message.
    detail : str, default=""
        Optional diagnostic detail.
    """

    def __init__(
        self,
        user_message: str = "Operation cancelled.",
        detail: str = "",
    ) -> None:
        super().__init__(user_message, detail)


class ArchiveError(ForgeError):
    """Base exception for BIG archive operations."""


class ArchiveNotFoundError(ArchiveError):
    """Raised when an archive file, target directory, or virtual entry is missing."""


class ArchiveFormatError(ArchiveError):
    """Raised when a BIG archive violates EA BIG4 format or 32-bit size limits."""


class ArchiveSecurityError(ArchiveError):
    """Raised when an archive triggers lotm security or amplification protections."""


class ArchiveIOError(ArchiveError):
    """Raised on filesystem I/O failures, file locks, or closed archive handles."""


class ArchiveValidationError(ArchiveError):
    """Raised when caller arguments fail domain validation rules."""


class SettingsError(ForgeError):
    """Raised when user application settings cannot be read or persisted."""


def raise_translated_archive_error(
    exc: Exception,
    operation: str,
    *,
    was_cancelled: bool = False,
) -> NoReturn:
    """
    Translate a native `lotm` or standard library exception into a `ForgeError`.

    Parameters
    ----------
    exc : Exception
        Original exception caught at the `lotm.big` boundary.
    operation : str
        Short imperative description of the failing operation (e.g., ``"open"``).
    was_cancelled : bool, default=False
        Indicates whether the caller requested cooperative cancellation before
        `exc` was raised.

    Raises
    ------
    OperationCancelledError
        If `exc` is a `BigCancelledError`, or `was_cancelled` is ``True`` and `exc`
        is a `BigArchiveError`.
    ArchiveSecurityError
        If `exc` is a `BigSecurityError`.
    ArchiveFormatError
        If `exc` is a `BigFormatError`.
    ArchiveNotFoundError
        If `exc` is `BigEntryNotFoundError`, `FileNotFoundError`,
        `NotADirectoryError`, or `KeyError`.
    ArchiveValidationError
        If `exc` is `ValueError`.
    ArchiveIOError
        If `exc` is `BigArchiveError` or `OSError`.
    ArchiveError
        Fallback for any unexpected archive exception.
    """
    detail = str(exc)

    if isinstance(exc, ForgeError):
        raise exc
    if isinstance(exc, BigCancelledError) or (
        was_cancelled and isinstance(exc, BigArchiveError)
    ):
        raise OperationCancelledError(f"Cancelled {operation}.", detail) from exc
    if isinstance(exc, BigSecurityError):
        raise ArchiveSecurityError(
            f"Security check blocked {operation}.",
            detail,
        ) from exc
    if isinstance(exc, BigFormatError):
        raise ArchiveFormatError(
            f"Invalid or unsupported BIG4 format while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(
        exc,
        (BigEntryNotFoundError, FileNotFoundError, NotADirectoryError, KeyError),
    ):
        raise ArchiveNotFoundError(
            "Required path or archive entry was not found while trying to "
            f"{operation}.",
            detail,
        ) from exc
    if isinstance(exc, ValueError):
        raise ArchiveValidationError(
            f"Invalid input for {operation}.",
            detail,
        ) from exc
    if isinstance(exc, (BigArchiveError, OSError)):
        raise ArchiveIOError(
            f"I/O failure while trying to {operation}.",
            detail,
        ) from exc

    raise ArchiveError(
        f"Unexpected error while trying to {operation}.",
        detail,
    ) from exc


__all__ = [
    "ArchiveError",
    "ArchiveFormatError",
    "ArchiveIOError",
    "ArchiveNotFoundError",
    "ArchiveSecurityError",
    "ArchiveValidationError",
    "ForgeError",
    "OperationCancelledError",
    "SettingsError",
    "raise_translated_archive_error",
]
