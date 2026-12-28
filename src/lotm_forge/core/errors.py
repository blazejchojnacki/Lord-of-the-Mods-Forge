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
from lotm.ini import (
    IniAmbiguousMatchError,
)
from lotm.ini import (
    IniError as LotmIniError,
)
from lotm.ini import (
    IniIoError as LotmIniIoError,
)
from lotm.ini import (
    IniParseError as LotmIniParseError,
)
from lotm.ini import (
    IniSecurityError as LotmIniSecurityError,
)
from lotm.lua import LuaError as LotmLuaError
from lotm.strings import (
    StrAmbiguousMatchError,
)
from lotm.strings import (
    StrError as LotmStrError,
)
from lotm.strings import (
    StrIoError as LotmStrIoError,
)
from lotm.strings import (
    StrParseError as LotmStrParseError,
)
from lotm.strings import (
    StrSecurityError as LotmStrSecurityError,
)
from lotm.workspace import (
    WorkspaceCancelledError,
    WorkspaceDocumentsReleasedError,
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


class IniError(ForgeError):
    """Base exception for SAGE INI/INC document operations."""


class IniParseForgeError(IniError):
    """
    Raised when an INI/INC document violates syntax or structural rules.

    Parameters
    ----------
    user_message : str
        Clear, actionable summary suitable for display in UI dialogs.
    detail : str, default=""
        Optional technical diagnostic detail.
    line : int | None, default=None
        Optional 1-based line number associated with the parse error.
    column : int | None, default=None
        Optional 1-based column number associated with the parse error.
    """

    def __init__(
        self,
        user_message: str,
        detail: str = "",
        *,
        line: int | None = None,
        column: int | None = None,
    ) -> None:
        self.line = line
        self.column = column
        super().__init__(user_message, detail)


class IniSecurityForgeError(IniError):
    """Raised when an INI/INC input exceeds size, depth, or chroot limits."""


class IniIOError(IniError):
    """Raised when an INI/INC file cannot be read or written."""


class IniValidationError(IniError):
    """Raised when an INI/INC operation receives invalid arguments or paths."""


class StrDocumentError(ForgeError):
    """Base exception for SAGE `.str` localization document operations."""


class StrParseForgeError(StrDocumentError):
    """Raised when a `.str` localization document fails strict parsing."""


class StrSecurityForgeError(StrDocumentError):
    """Raised when a `.str` input exceeds file size or SAGE buffer limits."""


class StrIOError(StrDocumentError):
    """Raised when a `.str` file cannot be read or written."""


class StrValidationError(StrDocumentError):
    """Raised when a `.str` operation receives invalid keys, rows, or values."""


class WorkspaceError(ForgeError):
    """Base exception for cross-file workspace indexing, analysis, and tracing."""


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


def raise_translated_ini_error(exc: Exception, operation: str) -> NoReturn:
    """
    Translate a native `lotm.ini` or standard library exception into `IniError`.

    Parameters
    ----------
    exc : Exception
        Original exception caught at the `lotm.ini` boundary.
    operation : str
        Short imperative description of the failing operation.

    Raises
    ------
    IniSecurityForgeError
        If `exc` is a `lotm.ini.IniSecurityError`.
    IniParseForgeError
        If `exc` is a `lotm.ini.IniParseError`.
    IniIOError
        If `exc` is `lotm.ini.IniIoError`, `FileNotFoundError`,
        `NotADirectoryError`, or `OSError`.
    IniValidationError
        If `exc` is `lotm.ini.IniAmbiguousMatchError` or `ValueError`.
    IniError
        Fallback for other `lotm.ini.IniError` or unexpected exceptions.
    """
    detail = str(exc)

    if isinstance(exc, ForgeError):
        raise exc
    if isinstance(exc, LotmIniSecurityError):
        raise IniSecurityForgeError(
            f"Security limit blocked {operation}.",
            detail,
        ) from exc
    if isinstance(exc, LotmIniParseError):
        raw_line = getattr(exc, "line", None)
        raw_col = getattr(exc, "column", None)
        line = raw_line if isinstance(raw_line, int) else None
        column = raw_col if isinstance(raw_col, int) else None
        raise IniParseForgeError(
            f"Failed to parse INI/INC while trying to {operation}.",
            detail,
            line=line,
            column=column,
        ) from exc
    if isinstance(
        exc, (LotmIniIoError, FileNotFoundError, NotADirectoryError, OSError)
    ):
        raise IniIOError(
            f"I/O failure while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, IniAmbiguousMatchError):
        raise IniValidationError(
            f"Invalid INI/INC input while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, LotmIniError):
        raise IniError(
            f"INI/INC error while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, ValueError):
        raise IniValidationError(
            f"Invalid INI/INC input while trying to {operation}.",
            detail,
        ) from exc
    raise IniError(
        f"Unexpected error while trying to {operation}.",
        detail,
    ) from exc


def raise_translated_str_error(exc: Exception, operation: str) -> NoReturn:
    """
    Translate a native `lotm.strings` or stdlib exception into `StrDocumentError`.

    Parameters
    ----------
    exc : Exception
        Original exception caught at the `lotm.strings` boundary.
    operation : str
        Short imperative description of the failing operation.

    Raises
    ------
    StrSecurityForgeError
        If `exc` is a `lotm.strings.StrSecurityError`.
    StrParseForgeError
        If `exc` is a `lotm.strings.StrParseError`.
    StrIOError
        If `exc` is `lotm.strings.StrIoError`, `FileNotFoundError`,
        `NotADirectoryError`, or `OSError`.
    StrValidationError
        If `exc` is `lotm.strings.StrAmbiguousMatchError` or `ValueError`.
    StrDocumentError
        Fallback for other `lotm.strings.StrError` or unexpected exceptions.
    """
    detail = str(exc)

    if isinstance(exc, ForgeError):
        raise exc
    if isinstance(exc, LotmStrSecurityError):
        raise StrSecurityForgeError(
            f"Security limit blocked {operation}.",
            detail,
        ) from exc
    if isinstance(exc, LotmStrParseError):
        raise StrParseForgeError(
            f"Failed to parse STR while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(
        exc, (LotmStrIoError, FileNotFoundError, NotADirectoryError, OSError)
    ):
        raise StrIOError(
            f"I/O failure while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, StrAmbiguousMatchError):
        raise StrValidationError(
            f"Invalid STR input while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, LotmStrError):
        raise StrDocumentError(
            f"STR error while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, ValueError):
        raise StrValidationError(
            f"Invalid STR input while trying to {operation}.",
            detail,
        ) from exc
    raise StrDocumentError(
        f"Unexpected error while trying to {operation}.",
        detail,
    ) from exc


def raise_translated_workspace_error(
    exc: Exception,
    operation: str,
    *,
    was_cancelled: bool = False,
) -> NoReturn:
    """
    Translate a native `lotm.workspace` or stdlib exception into `WorkspaceError`.

    Parameters
    ----------
    exc : Exception
        Original exception caught at the `lotm.workspace` boundary.
    operation : str
        Short imperative description of the failing operation.
    was_cancelled : bool, default=False
        Whether the caller's progress callback requested cancellation.

    Raises
    ------
    OperationCancelledError
        If `exc` is `WorkspaceCancelledError` or cancellation was requested.
    WorkspaceError
        For released AST documents, missing paths, archive/parse/validation
        failures, filesystem errors, or unexpected faults.
    """
    detail = str(exc)

    if isinstance(exc, ForgeError):
        raise exc
    if isinstance(exc, (WorkspaceCancelledError, BigCancelledError)) or (
        was_cancelled and isinstance(exc, (BigArchiveError, RuntimeError))
    ):
        raise OperationCancelledError(f"Cancelled {operation}.", detail) from exc
    if isinstance(exc, WorkspaceDocumentsReleasedError):
        raise WorkspaceError(
            f"Workspace AST documents were released before {operation}.",
            detail,
        ) from exc
    if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        raise WorkspaceError(
            f"Workspace path not found while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, BigArchiveError):
        raise WorkspaceError(
            f"Archive error while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, (LotmIniError, LotmStrError, LotmLuaError)):
        raise WorkspaceError(
            f"Parse or validation error while trying to {operation}.",
            detail,
        ) from exc
    if isinstance(exc, ValueError):
        raise WorkspaceError(
            f"Invalid workspace input for {operation}.",
            detail,
        ) from exc
    if isinstance(exc, OSError):
        raise WorkspaceError(
            f"Filesystem error while trying to {operation}.",
            detail,
        ) from exc
    raise WorkspaceError(
        f"Unexpected workspace error while trying to {operation}.",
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
    "IniError",
    "IniIOError",
    "IniParseForgeError",
    "IniSecurityForgeError",
    "IniValidationError",
    "OperationCancelledError",
    "SettingsError",
    "StrDocumentError",
    "StrIOError",
    "StrParseForgeError",
    "StrSecurityForgeError",
    "StrValidationError",
    "WorkspaceError",
    "raise_translated_archive_error",
    "raise_translated_ini_error",
    "raise_translated_str_error",
    "raise_translated_workspace_error",
]
