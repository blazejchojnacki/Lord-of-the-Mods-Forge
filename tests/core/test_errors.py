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

from lotm_forge.core.errors import (
    ArchiveError,
    ArchiveFormatError,
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveSecurityError,
    ArchiveValidationError,
    ForgeError,
    OperationCancelledError,
    raise_translated_archive_error,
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
