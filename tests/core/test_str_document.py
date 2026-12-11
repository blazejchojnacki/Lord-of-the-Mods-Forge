"""
@file tests/core/test_str_document.py
@brief Unit tests for StrFormatOptionsSpec, StrDocumentSession, and preview snapshots.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from lotm.strings import MAX_STR_FILE_SIZE

from lotm_forge.core.errors import StrIOError, StrSecurityForgeError, StrValidationError
from lotm_forge.core.format_options import FormatPreset, StrFormatOptionsSpec
from lotm_forge.core.str_document import (
    StrDocumentSession,
    StrEntrySnapshot,
    build_str_preview_snapshot,
)


def _sample_str_bytes() -> bytes:
    return (
        b"// Top-level header comment\r\n"
        b"\r\n"
        b"OBJECT:GondorSoldier\r\n"
        b'"Gondor Soldier"\r\n'
        b"END\r\n"
        b"\r\n"
        b"// Interleaved standalone comment\r\n"
        b"\r\n"
        b"object:gondorsoldier\r\n"
        b'"Duplicate Soldier"\r\n'
        b"END\r\n"
        b"\r\n"
        b"CONTROLBAR:BuildSoldier\r\n"
        b'"Recruit Gondor Soldiers\\nCost: 200"\r\n'
        b"END\r\n"
    )


def test_str_format_options_spec_roundtrips() -> None:
    preserve = StrFormatOptionsSpec.from_preset(FormatPreset.PRESERVE, indent="  ")
    canonical = StrFormatOptionsSpec.from_preset(FormatPreset.CANONICAL, indent="\t")
    assert preserve.normalize_end_tokens is False
    assert canonical.normalize_end_tokens is True

    from_lotm = StrFormatOptionsSpec.from_lotm(canonical.to_lotm())
    assert from_lotm.indent == "\t"
    assert from_lotm.normalize_end_tokens is True

    assert StrFormatOptionsSpec.from_dict(canonical.to_dict()) == canonical
    assert StrFormatOptionsSpec.from_dict(None) == StrFormatOptionsSpec()
    assert StrFormatOptionsSpec.from_dict({"indent": "bad"}) == StrFormatOptionsSpec()


def test_str_session_from_disk_and_pre_read_size_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    str_path = tmp_path / "lotr.str"
    str_path.write_bytes(_sample_str_bytes())

    session = StrDocumentSession.from_disk(str_path)
    assert session.name == "lotr.str"
    assert session.line_ending == "\r\n"
    assert session.original_bytes == _sample_str_bytes()
    assert len(session.entries) == 3

    with pytest.raises(StrIOError):
        StrDocumentSession.from_disk(tmp_path / "missing.str")

    class _FakeStat:
        st_mode = stat.S_IFREG | 0o644
        st_size = MAX_STR_FILE_SIZE + 1

    def fail_if_read_called(_self: Path) -> bytes:
        raise AssertionError("read_bytes must not be called for oversized STR files")

    monkeypatch.setattr(Path, "stat", lambda self, **_kw: _FakeStat())
    monkeypatch.setattr(Path, "read_bytes", fail_if_read_called)
    with pytest.raises(StrSecurityForgeError):
        StrDocumentSession.from_disk(str_path)


def test_str_session_edits_rollback_comments_and_duplicates() -> None:
    session = StrDocumentSession.from_bytes("lotr.str", _sample_str_bytes())
    assert session.duplicate_keys() == ("OBJECT:GondorSoldier",)
    assert session.entries[0].full_key == "OBJECT:GondorSoldier"

    # Reject raw newline in text and roll back all entry fields atomically.
    with pytest.raises(StrValidationError):
        session.edit_entry(
            0,
            StrEntrySnapshot(
                category="NEWCAT",
                identifier="ChangedId",
                text="line1\nline2",
            ),
        )
    assert session.entries[0].category == "OBJECT"
    assert session.entries[0].identifier == "GondorSoldier"
    assert session.entries[0].text == "Gondor Soldier"

    # Valid edit clears the duplicate key collision.
    session.edit_entry(
        1,
        StrEntrySnapshot(
            category="OBJECT",
            identifier="TowerGuard",
            text="Tower Guard",
            comment="before",
            header_comment="inline",
            end_token="End",
            end_comment="end note",
        ),
    )
    assert session.duplicate_keys() == ()
    assert session.entries[1].identifier == "TowerGuard"

    # Insert middle & append, remove, and move while preserving standalone comments.
    inserted_row = session.insert_entry(
        1,
        StrEntrySnapshot(category="MISC", identifier="Yes", text="Yes"),
    )
    assert inserted_row == 1
    append_row = session.insert_entry(
        len(session.entries),
        StrEntrySnapshot(category="MISC", identifier="No", text="No"),
    )
    assert append_row == 4

    moved_down = session.move_entry(0, 3)
    assert moved_down == 3
    moved_up = session.move_entry(3, 0)
    assert moved_up == 0
    assert session.move_entry(1, 1) == 1

    removed = session.remove_entry(1)
    assert removed.full_key == "MISC:Yes"
    rendered = session.render(StrFormatOptionsSpec.canonical())
    assert "; Top-level header comment" in rendered
    assert "; Interleaved standalone comment" in rendered

    # Bounds rejections.
    with pytest.raises(StrValidationError):
        session.edit_entry(99, StrEntrySnapshot(category="A", identifier="B", text="C"))
    with pytest.raises(StrValidationError):
        session.insert_entry(
            -1, StrEntrySnapshot(category="A", identifier="B", text="C")
        )
    with pytest.raises(StrValidationError):
        session.remove_entry(99)
    with pytest.raises(StrValidationError):
        session.move_entry(0, 99)


def test_str_session_encoding_utf16_fallback_and_reload() -> None:
    utf16_payload = b"\xff\xfe" + 'MISC:Title\r\n"Title"\r\nEND\r\n'.encode("utf-16-le")
    session = StrDocumentSession.from_bytes("utf16.str", utf16_payload)
    assert session.line_ending == "\r\n"

    session.edit_entry(
        0,
        StrEntrySnapshot(category="MISC", identifier="Title", text="Ring \u2605"),
    )
    cp_bytes, warning = session.serialize_bytes(encoding="cp1252")
    assert warning is not None
    assert "cp1252" in warning
    assert b"\r\n" in cp_bytes

    with pytest.raises(StrValidationError):
        session.serialize_bytes(encoding="bogus-encoding-xyz")

    reloaded_bytes = b'GUI:Ok\n"OK"\nEND\n'
    session.reload_from_bytes(reloaded_bytes, update_original=True)
    assert session.original_bytes == reloaded_bytes
    assert str(session.line_ending) == "\n"
    assert [e.full_key for e in session.entries] == ["GUI:Ok"]


def test_build_str_preview_snapshot_normal_and_truncated() -> None:
    full = build_str_preview_snapshot(
        "lotr.str",
        _sample_str_bytes(),
        truncated=False,
        options=StrFormatOptionsSpec.canonical(),
    )
    assert full.truncated is False
    assert full.entry_count == 3
    assert full.category_counts == (("CONTROLBAR", 1), ("OBJECT", 1), ("object", 1))
    assert full.duplicate_keys == ("OBJECT:GondorSoldier",)

    trunc = build_str_preview_snapshot(
        "lotr.str",
        b'\xef\xbb\xbfMISC:Ok\n"Ok"\nEND\n',
        truncated=True,
    )
    assert trunc.truncated is True
    assert trunc.source_encoding == "utf-8-sig"
    assert trunc.entry_count == 0

    trunc_le = build_str_preview_snapshot(
        "le.str",
        b"\xff\xfe" + 'MISC:Ok\r\n"Ok"\r\nEND\r\n'.encode("utf-16-le"),
        truncated=True,
    )
    assert trunc_le.source_encoding == "utf-16-le"
    trunc_be = build_str_preview_snapshot(
        "be.str",
        b"\xfe\xff" + 'MISC:Ok\r\n"Ok"\r\nEND\r\n'.encode("utf-16-be"),
        truncated=True,
    )
    assert trunc_be.source_encoding == "utf-16-be"

    with pytest.raises(StrSecurityForgeError):
        StrDocumentSession.from_bytes("huge.str", b"x" * (MAX_STR_FILE_SIZE + 1))
