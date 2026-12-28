"""
@file tests/core/test_errors.py
@brief Unit tests for ForgeError hierarchy and lotm exception translation.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import pytest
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

from lotm_forge.core.errors import (
    ArchiveError,
    ArchiveFormatError,
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveSecurityError,
    ArchiveValidationError,
    ForgeError,
    IniError,
    IniIOError,
    IniParseForgeError,
    IniSecurityForgeError,
    IniValidationError,
    OperationCancelledError,
    StrDocumentError,
    StrIOError,
    StrParseForgeError,
    StrSecurityForgeError,
    StrValidationError,
    WorkspaceError,
    raise_translated_archive_error,
    raise_translated_ini_error,
    raise_translated_str_error,
    raise_translated_workspace_error,
)


def test_forge_error_message_formatting() -> None:
    plain = ForgeError("Something failed.")
    assert plain.user_message == "Something failed."
    assert plain.detail == ""
    assert str(plain) == "Something failed."

    detailed = ForgeError("Could not open file", "permission denied")
    assert detailed.user_message == "Could not open file"
    assert detailed.detail == "permission denied"
    assert str(detailed) == "Could not open file: permission denied"


def test_operation_cancelled_error_defaults() -> None:
    err = OperationCancelledError()
    assert err.user_message == "Operation cancelled."
    assert err.detail == ""


def test_translate_passes_through_existing_forge_error() -> None:
    original = ArchiveValidationError("Bad value", "negative")
    with pytest.raises(ArchiveValidationError) as exc_info:
        raise_translated_archive_error(original, "validate")
    assert exc_info.value is original


def test_translate_cancelled_big_archive_error() -> None:
    native = BigArchiveError("cancelled by callback")
    with pytest.raises(OperationCancelledError) as exc_info:
        raise_translated_archive_error(native, "extract archive", was_cancelled=True)
    assert exc_info.value.__cause__ is native
    assert "extract archive" in exc_info.value.user_message
    assert exc_info.value.detail == "cancelled by callback"


@pytest.mark.parametrize(
    ("source_exc", "expected_type"),
    [
        (BigCancelledError("native cancel"), OperationCancelledError),
        (BigEntryNotFoundError("data\\missing.ini"), ArchiveNotFoundError),
        (BigSecurityError("zip-slip blocked"), ArchiveSecurityError),
        (BigFormatError("bad magic"), ArchiveFormatError),
        (FileNotFoundError("missing.big"), ArchiveNotFoundError),
        (NotADirectoryError("not a dir"), ArchiveNotFoundError),
        (KeyError("data\\missing.ini"), ArchiveNotFoundError),
        (ValueError("duplicate entry"), ArchiveValidationError),
        (BigArchiveError("stream failed"), ArchiveIOError),
        (OSError("disk full"), ArchiveIOError),
        (RuntimeError("unexpected"), ArchiveError),
    ],
)
def test_translate_maps_native_and_stdlib_exceptions(
    source_exc: Exception,
    expected_type: type[ForgeError],
) -> None:
    with pytest.raises(expected_type) as exc_info:
        raise_translated_archive_error(source_exc, "process archive")
    assert exc_info.value.__cause__ is source_exc
    assert "process archive" in exc_info.value.user_message
    assert exc_info.value.detail == str(source_exc)


def test_ini_parse_forge_error_line_and_column_attributes() -> None:
    err = IniParseForgeError("Parse failed", "unexpected End", line=12, column=4)
    assert err.line == 12
    assert err.column == 4


def test_translate_ini_passes_through_existing_forge_error() -> None:
    original = IniValidationError("Invalid value", "out of range")
    with pytest.raises(IniValidationError) as exc_info:
        raise_translated_ini_error(original, "edit INI")
    assert exc_info.value is original


class _LineAwareIniParseError(LotmIniParseError):
    """Stub IniParseError exposing optional line/column metadata."""

    line = 7
    column = 3


def test_translate_ini_parse_extracts_optional_line_and_column() -> None:
    native = _LineAwareIniParseError("syntax error")
    with pytest.raises(IniParseForgeError) as exc_info:
        raise_translated_ini_error(native, "parse INI")
    assert exc_info.value.line == 7
    assert exc_info.value.column == 3


@pytest.mark.parametrize(
    ("source_exc", "expected_type"),
    [
        (LotmIniSecurityError("depth exceeded"), IniSecurityForgeError),
        (LotmIniParseError("missing End"), IniParseForgeError),
        (LotmIniIoError("read failed"), IniIOError),
        (FileNotFoundError("missing.ini"), IniIOError),
        (NotADirectoryError("not a dir"), IniIOError),
        (OSError("disk error"), IniIOError),
        (IniAmbiguousMatchError("multiple matches"), IniValidationError),
        (LotmIniError("generic ini fault"), IniError),
        (ValueError("bad node path"), IniValidationError),
        (RuntimeError("unexpected"), IniError),
    ],
)
def test_translate_maps_ini_exceptions(
    source_exc: Exception,
    expected_type: type[ForgeError],
) -> None:
    with pytest.raises(expected_type) as exc_info:
        raise_translated_ini_error(source_exc, "load INI")
    assert exc_info.value.__cause__ is source_exc
    assert "load INI" in exc_info.value.user_message
    assert exc_info.value.detail == str(source_exc)


def test_translate_str_passes_through_existing_forge_error() -> None:
    original = StrValidationError("Bad STR", "newline")
    with pytest.raises(StrValidationError) as exc_info:
        raise_translated_str_error(original, "edit STR")
    assert exc_info.value is original


@pytest.mark.parametrize(
    ("source_exc", "expected_type"),
    [
        (LotmStrSecurityError("size exceeded"), StrSecurityForgeError),
        (LotmStrParseError("unclosed quote"), StrParseForgeError),
        (LotmStrIoError("write failed"), StrIOError),
        (FileNotFoundError("lotr.str"), StrIOError),
        (NotADirectoryError("not a dir"), StrIOError),
        (OSError("permission denied"), StrIOError),
        (StrAmbiguousMatchError("ambiguous key"), StrValidationError),
        (LotmStrError("generic str fault"), StrDocumentError),
        (ValueError("invalid identifier"), StrValidationError),
        (RuntimeError("unexpected"), StrDocumentError),
    ],
)
def test_translate_maps_str_exceptions(
    source_exc: Exception,
    expected_type: type[ForgeError],
) -> None:
    with pytest.raises(expected_type) as exc_info:
        raise_translated_str_error(source_exc, "load STR")
    assert exc_info.value.__cause__ is source_exc
    assert "load STR" in exc_info.value.user_message
    assert exc_info.value.detail == str(source_exc)


def test_translate_workspace_passes_through_existing_forge_error() -> None:
    original = WorkspaceError("Bad workspace", "details")
    with pytest.raises(WorkspaceError) as exc_info:
        raise_translated_workspace_error(original, "index workspace")
    assert exc_info.value is original


def test_translate_workspace_cancelled_flag_maps_to_operation_cancelled() -> None:
    native = RuntimeError("callback stopped")
    with pytest.raises(OperationCancelledError) as exc_info:
        raise_translated_workspace_error(
            native,
            "analyze workspace",
            was_cancelled=True,
        )
    assert exc_info.value.__cause__ is native
    assert "analyze workspace" in exc_info.value.user_message


@pytest.mark.parametrize(
    ("source_exc", "expected_type"),
    [
        (WorkspaceCancelledError("user cancelled"), OperationCancelledError),
        (BigCancelledError("big cancel"), OperationCancelledError),
        (WorkspaceDocumentsReleasedError("released"), WorkspaceError),
        (FileNotFoundError("missing dir"), WorkspaceError),
        (NotADirectoryError("not a dir"), WorkspaceError),
        (BigArchiveError("archive closed"), WorkspaceError),
        (LotmIniError("ini parse fail"), WorkspaceError),
        (LotmStrError("str parse fail"), WorkspaceError),
        (LotmLuaError("lua parse fail"), WorkspaceError),
        (ValueError("bad filter"), WorkspaceError),
        (OSError("disk error"), WorkspaceError),
        (RuntimeError("unexpected"), WorkspaceError),
    ],
)
def test_translate_maps_workspace_exceptions(
    source_exc: Exception,
    expected_type: type[ForgeError],
) -> None:
    with pytest.raises(expected_type) as exc_info:
        raise_translated_workspace_error(source_exc, "index workspace")
    assert exc_info.value.__cause__ is source_exc
    assert "index workspace" in exc_info.value.user_message
    assert exc_info.value.detail == str(source_exc)
