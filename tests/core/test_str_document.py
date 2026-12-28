"""
@file tests/core/test_str_document.py
@brief Unit tests for StrFormatOptionsSpec, StrDocumentSession, and preview snapshots.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Self

import pytest
from lotm.strings import MAX_STR_FILE_SIZE

from lotm_forge.core.errors import (
    StrDocumentError,
    StrIOError,
    StrSecurityForgeError,
    StrValidationError,
)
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

    class _FakeHandle:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def fileno(self) -> int:
            return 42

        def read(self, _size: int = -1) -> bytes:
            raise AssertionError("read must not be called for oversized STR files")

    monkeypatch.setattr(Path, "open", lambda _self, *_a, **_kw: _FakeHandle())
    monkeypatch.setattr(os, "fstat", lambda _fd: _FakeStat())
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


def test_str_session_encoding_utf16_fallback_and_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    utf16_payload = b"\xff\xfe" + 'MISC:Title\r\n"Title"\r\nEND\r\n'.encode("utf-16-le")
    session = StrDocumentSession.from_bytes("utf16.str", utf16_payload)
    assert session.has_bom is True
    assert session.line_ending == "\r\n"
    assert session.entries[0].source_line == 1
    assert session.entries[0].source_end_line == 3
    assert session.diagnostics() == ()

    utf16_out, warn_u16 = session.serialize_bytes()
    assert warn_u16 is None
    assert utf16_out.startswith(b"\xff\xfe")

    be_session = StrDocumentSession.from_bytes(
        "be.str",
        b"\xfe\xff" + 'MISC:Title\r\n"Title"\r\nEND\r\n'.encode("utf-16-be"),
    )
    assert be_session.has_bom is True
    be_out, warn_be = be_session.serialize_bytes()
    assert warn_be is None
    assert be_out.startswith(b"\xfe\xff")

    bom_session = StrDocumentSession.from_bytes(
        "bom.str",
        b'\xef\xbb\xbfMISC:Title\n"Title"\nEND\n',
    )
    assert bom_session.has_bom is True
    bom_out, warn_bom = bom_session.serialize_bytes()
    assert warn_bom is None
    assert bom_out.startswith(b"\xef\xbb\xbf")

    lf_out, warn_lf = session.serialize_bytes(encoding="utf-8", line_ending="\n")
    assert warn_lf is None
    assert b"\r\n" not in lf_out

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

    class _FailingValidateStrDoc:
        def validate(self) -> list[object]:
            raise OSError("str validate boom")

    with monkeypatch.context() as mp:
        mp.setattr(session, "_doc", _FailingValidateStrDoc())
        with pytest.raises(StrIOError, match=r"validate 'utf16\.str'"):
            session.diagnostics()

    reloaded_bytes = b'GUI:Ok\n"OK"\nEND\n'
    session.reload_from_bytes(reloaded_bytes, update_original=True)
    assert session.original_bytes == reloaded_bytes
    assert session.has_bom is False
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
    assert any(d.code == "duplicate-key" for d in full.diagnostics)
    assert full.entries[0].source_line > 0
    assert full.entries[0].source_end_line >= full.entries[0].source_line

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


def test_str_session_reclaim_retired_and_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial = _sample_str_bytes()
    session = StrDocumentSession.from_bytes("lotr.str", initial)

    # Mutate entries to retire StableVector slots and keep new_original_bytes=None.
    session.remove_entry(1)
    session.edit_entry(
        0,
        StrEntrySnapshot(
            category="OBJECT",
            identifier="GondorSoldier",
            text="Compacted Soldier",
        ),
    )
    doc_before = session._doc

    session.reclaim_retired()
    assert session._doc is not doc_before
    assert session.original_bytes == initial
    assert session.line_ending == "\r\n"
    assert [e.text for e in session.entries] == [
        "Compacted Soldier",
        "Recruit Gondor Soldiers\\nCost: 200",
    ]

    # Passing new_original_bytes updates baseline bytes and line_ending.
    new_baseline = b'OBJECT:GondorSoldier\n"Compacted Soldier"\nEND\n'
    doc_before_second = session._doc
    session.reclaim_retired(new_original_bytes=new_baseline)
    assert session._doc is not doc_before_second
    assert session.original_bytes == new_baseline
    assert str(session.line_ending) == "\n"
    assert session.entries[0].text == "Compacted Soldier"

    # Error translation when C++ clone() fails.
    class _FailingCloneStrDoc:
        source_encoding = "utf-8"

        def clone(self) -> object:
            raise OSError("str clone io failure")

    with monkeypatch.context() as mp:
        mp.setattr(session, "_doc", _FailingCloneStrDoc())
        with pytest.raises(StrIOError, match=r"compact 'lotr\.str'"):
            session.reclaim_retired()

    # clear() releases native entries and resets row index.
    session.clear()
    assert len(session._doc) == 0
    assert session.entries == ()
    assert session.render() == ""

    # Non-UTF-8 encoding survives native clone() inside reclaim_retired().
    cp_str_bytes = 'MISC:Cafe\r\n"Café Élodie"\r\nEND\r\n'.encode("cp1252")
    cp_str_session = StrDocumentSession.from_bytes("cp.str", cp_str_bytes)
    assert cp_str_session.source_encoding == "cp1252"
    cp_str_session.reclaim_retired()
    assert cp_str_session.source_encoding == "cp1252"
    assert cp_str_session.line_ending == "\r\n"

    # UTF-16LE CRLF baseline bytes preserve CRLF even on a UTF-8 session.
    u8_str_session = StrDocumentSession.from_bytes(
        "u8.str",
        b'MISC:Cafe\n"Cafe"\nEND\n',
    )
    assert u8_str_session.line_ending == "\n"
    u16_crlf = b"\xff\xfe" + 'MISC:Cafe\r\n"Cafe"\r\nEND\r\n'.encode("utf-16-le")
    u8_str_session.reclaim_retired(new_original_bytes=u16_crlf)
    assert str(u8_str_session.line_ending) == "\r\n"


def test_str_session_additional_bounds_and_error_translation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = StrDocumentSession.from_bytes("edge.str", _sample_str_bytes())

    with pytest.raises(StrValidationError, match="Source row"):
        session.move_entry(-1, 0)

    with pytest.raises(StrSecurityForgeError):
        session.reload_from_bytes(b"x" * (MAX_STR_FILE_SIZE + 1))

    with monkeypatch.context() as mp:
        mp.setattr(
            "lotm_forge.core.str_document.parse_str",
            lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad str")),
        )
        with pytest.raises(StrValidationError, match=r"reload 'edge\.str'"):
            session.reload_from_bytes(b'GUI:Ok\n"OK"\nEND\n')

    class _FailingStrDoc:
        def __init__(self, real_doc: object) -> None:
            self._real = real_doc

        def __len__(self) -> int:
            return len(self._real)  # type: ignore[arg-type]

        def __iter__(self) -> object:
            return iter(self._real)  # type: ignore[call-overload]

        def __getitem__(self, idx: int) -> object:
            return self._real[idx]  # type: ignore[index]

        def pop(self, _idx: int) -> object:
            raise RuntimeError("pop failed")

        def move(self, _src: int, _dst: int) -> None:
            raise RuntimeError("move failed")

        def print(self, _opts: object = None) -> str:
            raise RuntimeError("print failed")

    with monkeypatch.context() as mp:
        mp.setattr(session, "_doc", _FailingStrDoc(session._doc))
        with pytest.raises(StrDocumentError, match="remove STR entry"):
            session.remove_entry(0)
        with pytest.raises(StrDocumentError, match="move STR entry"):
            session.move_entry(0, 1)
        with pytest.raises(StrDocumentError, match=r"render 'edge\.str'"):
            session.render()
