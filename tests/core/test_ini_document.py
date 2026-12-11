"""
@file tests/core/test_ini_document.py
@brief Unit tests for format options, encoding helpers, and IniDocumentSession.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from lotm.ini import MAX_INI_FILE_SIZE

from lotm_forge.core.errors import IniIOError, IniSecurityForgeError, IniValidationError
from lotm_forge.core.format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    apply_line_ending,
    detect_line_ending,
    encode_document_text,
)
from lotm_forge.core.ini_document import (
    IniDocumentSession,
    IniNodeKind,
    IniNodeSnapshot,
    build_ini_preview_snapshot,
)


def _sample_ini_bytes() -> bytes:
    return (
        b"; leading comment\r\n"
        b"#define UNIT_HP 200\r\n"
        b'#include "shared.inc"\r\n'
        b"Object GondorSoldier\r\n"
        b"    DisplayName = OBJECT:GondorSoldier\r\n"
        b"    Draw = W3DModelDraw ModuleTag_01\r\n"
        b"        DefaultModelConditionState\r\n"
        b"            Model = GUSoldier_SKN\r\n"
        b"        End\r\n"
        b"    End\r\n"
        b"    Body = ActiveBody ModuleTag_02\r\n"
        b"        MaxHealth = UNIT_HP\r\n"
        b"    End\r\n"
        b"    BeginScript\r\n"
        b"        SetHealth 100\r\n"
        b"    EndScript\r\n"
        b"End\r\n"
    )


def test_format_options_spec_and_encoding_helpers() -> None:
    preserve = IniFormatOptionsSpec.from_preset(FormatPreset.PRESERVE, indent="  ")
    canonical = IniFormatOptionsSpec.from_preset(FormatPreset.CANONICAL, indent="\t")
    assert preserve.enforce_equals is False
    assert canonical.enforce_equals is True
    assert canonical.indent == "\t"

    roundtripped = IniFormatOptionsSpec.from_lotm(canonical.to_lotm())
    assert roundtripped.indent == "\t"
    assert roundtripped.enforce_equals is True

    dict_roundtrip = IniFormatOptionsSpec.from_dict(canonical.to_dict())
    assert dict_roundtrip == canonical
    assert IniFormatOptionsSpec.from_dict(None) == IniFormatOptionsSpec()
    assert IniFormatOptionsSpec.from_dict({"indent": "bad", "enforce_equals": "x"}) == (
        IniFormatOptionsSpec()
    )

    assert detect_line_ending("A\r\nB\r\n".encode("utf-16-le"), "utf-16-le") == "\r\n"
    assert detect_line_ending("A\r\nB\r\n".encode("utf-16-be"), "utf-16-be") == "\r\n"
    assert detect_line_ending(b"A\nB\n", "utf-8") == "\n"
    assert apply_line_ending("A\r\nB\nC", "\r\n") == "A\r\nB\r\nC"

    utf16_le_bytes, warn_le = encode_document_text("Key = 1\r\n", "utf-16le")
    assert warn_le is None
    assert utf16_le_bytes.startswith(b"\xff\xfe")
    assert utf16_le_bytes.decode("utf-16") == "Key = 1\r\n"

    utf16_be_bytes, warn_be = encode_document_text("Key = 1\r\n", "utf-16be")
    assert warn_be is None
    assert utf16_be_bytes.startswith(b"\xfe\xff")

    bom_bytes, warn_bom = encode_document_text("Key = 1\n", "utf-8-sig")
    assert warn_bom is None
    assert bom_bytes.startswith(b"\xef\xbb\xbf")

    fallback_bytes, warn_cp = encode_document_text("Hero = Glorfindel \u2605", "cp1252")
    assert warn_cp is not None
    assert "cp1252" in warn_cp
    assert fallback_bytes == "Hero = Glorfindel \u2605".encode("utf-8")

    with pytest.raises(LookupError):
        encode_document_text("x", "not-a-real-codec-xyz")


def test_ini_session_from_disk_and_pre_read_size_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_path = tmp_path / "soldier.ini"
    ini_path.write_bytes(_sample_ini_bytes())

    session = IniDocumentSession.from_disk(ini_path)
    assert session.name == "soldier.ini"
    assert session.line_ending == "\r\n"
    assert session.original_bytes == _sample_ini_bytes()
    assert len(session.tree_root.children) == 4  # comment, define, include, Object

    missing = tmp_path / "missing.ini"
    with pytest.raises(IniIOError):
        IniDocumentSession.from_disk(missing)

    class _FakeStat:
        st_mode = stat.S_IFREG | 0o644
        st_size = MAX_INI_FILE_SIZE + 1

    def fail_if_read_called(_self: Path) -> bytes:
        raise AssertionError("read_bytes must not be called for oversized files")

    monkeypatch.setattr(Path, "stat", lambda self, **_kw: _FakeStat())
    monkeypatch.setattr(Path, "read_bytes", fail_if_read_called)
    with pytest.raises(IniSecurityForgeError):
        IniDocumentSession.from_disk(ini_path)


def test_ini_session_serialize_diagnostics_repair_and_reload() -> None:
    # Unclosed block produces diagnostic + safe repair.
    broken = b"Object UnclosedHero\n    MaxHealth = 500\n"
    session = IniDocumentSession.from_bytes("broken.ini", broken)
    diags = session.diagnostics()
    assert len(diags) >= 1

    repairs = session.repair(unsafe=False)
    assert isinstance(repairs, tuple)
    assert "End" in session.render()

    # Legacy cp1252 fallback warning + invalid encoding check.
    cp_session = IniDocumentSession.from_bytes(
        "cp.ini",
        b"Object UnitA\r\n    DisplayName = Hero\r\nEnd\r\n",
    )
    cp_session.edit_statement(
        (0, 0),
        key="DisplayName",
        value="Elf \u2605",
        has_equals=True,
    )
    encoded, warning = cp_session.serialize_bytes(encoding="cp1252")
    assert warning is not None
    assert "cp1252" in warning
    assert b"\r\n" in encoded

    with pytest.raises(IniValidationError):
        cp_session.serialize_bytes(encoding="invalid_codec_name")

    # Reload reclaims AST and optionally updates original_bytes.
    new_bytes = b"Object UnitB\n    MaxHealth = 42\nEnd\n"
    cp_session.reload_from_bytes(new_bytes, update_original=True)
    assert cp_session.original_bytes == new_bytes
    assert cp_session.line_ending == "\n"
    assert cp_session.snapshot_at((0,)).args == ("UnitB",)


def test_ini_session_edits_insert_remove_rollback_and_moves() -> None:
    session = IniDocumentSession.from_bytes("unit.ini", _sample_ini_bytes())
    root = session.tree_root
    assert root.node_path() == ()
    assert root.children[3].node_path() == (3,)
    assert root.children[3].children[0].node_path() == (3, 0)

    # Snapshot + edit block header + rollback on bad path.
    obj_snap = session.snapshot_at((3,))
    assert obj_snap.kind is IniNodeKind.BLOCK
    assert obj_snap.delimiter == "Object"
    assert obj_snap.args == ("GondorSoldier",)

    session.edit_block_header(
        (3,),
        property="",
        delimiter="Object",
        has_equals=False,
        args=("TowerGuard",),
        comment="header",
    )
    assert session.snapshot_at((3,)).args == ("TowerGuard",)

    # Statement edit + rollback on non-statement path.
    session.edit_statement((3, 0), key="DisplayName", value="OBJECT:TowerGuard")
    assert session.snapshot_at((3, 0)).value == "OBJECT:TowerGuard"
    with pytest.raises(IniValidationError):
        session.edit_statement((3,), key="Bad", value="Target")

    # Leaf edits: comment, define, include, script.
    session.edit_leaf((0,), IniNodeSnapshot(IniNodeKind.COMMENT, text="; updated"))
    assert session.snapshot_at((0,)).text == "; updated"
    session.edit_leaf(
        (1,),
        IniNodeSnapshot(IniNodeKind.DEFINE, text="#define UNIT_HP 250"),
    )
    assert session.snapshot_at((1,)).text == "#define UNIT_HP 250"
    session.edit_leaf(
        (2,),
        IniNodeSnapshot(IniNodeKind.INCLUDE, raw_path='"common.inc"'),
    )
    assert session.snapshot_at((2,)).raw_path == '"common.inc"'
    session.edit_leaf(
        (3, 3),
        IniNodeSnapshot(
            IniNodeKind.SCRIPT,
            end_token="EndScript",
            content=("SetHealth 250",),
        ),
    )
    assert session.snapshot_at((3, 3)).content == ("SetHealth 250",)
    with pytest.raises(IniValidationError):
        session.edit_leaf((3, 0), IniNodeSnapshot(IniNodeKind.COMMENT, text="; nope"))
    session.edit_leaf(
        (3, 0),
        IniNodeSnapshot(IniNodeKind.STATEMENT, text="NoArgFlag", comment="leaf text"),
    )
    assert session.snapshot_at((3, 0)).key == "NoArgFlag"
    session.edit_leaf(
        (3, 0),
        IniNodeSnapshot(
            IniNodeKind.STATEMENT,
            key="CustomFlag",
            value="On",
            has_equals=False,
        ),
    )
    assert session.snapshot_at((3, 0)).value == "On"

    # Reject non-block edit_block_header and out-of-bounds insert/move.
    with pytest.raises(IniValidationError):
        session.edit_block_header(
            (0,),
            property="",
            delimiter="Object",
            has_equals=False,
            args=("Fail",),
        )
    with pytest.raises(IniValidationError):
        session.insert_node(
            (),
            99,
            IniNodeSnapshot(IniNodeKind.COMMENT, text="; oob"),
        )
    assert session.move_node((3, 0), (3,), 0) == (3, 0)
    with pytest.raises(IniValidationError):
        session.move_node((3, 0), (3,), 99)

    # Insert all leaf kinds via _ast_from_snapshot.
    leaf_snaps = [
        IniNodeSnapshot(IniNodeKind.COMMENT, text="; extra comment"),
        IniNodeSnapshot(IniNodeKind.DEFINE, text="#define FLAG 1"),
        IniNodeSnapshot(IniNodeKind.INCLUDE, raw_path='"extra.inc"'),
        IniNodeSnapshot(
            IniNodeKind.STATEMENT,
            key="FlagOnly",
            value="",
            has_equals=False,
        ),
        IniNodeSnapshot(
            IniNodeKind.SCRIPT,
            name="BeginScript",
            end_token="EndScript",
            content=("NoOp",),
        ),
    ]
    for leaf in leaf_snaps:
        added_path = session.insert_node((), 0, leaf)
        assert session.snapshot_at(added_path).kind is leaf.kind
        session.remove_node(added_path)

    # Insert new block and remove it back.
    inserted_path = session.insert_node(
        (3,),
        1,
        IniNodeSnapshot(
            IniNodeKind.BLOCK,
            property="",
            delimiter="Behavior",
            has_equals=True,
            args=("AIUpdateInterface", "ModuleTag_AI"),
            children=(
                IniNodeSnapshot(
                    IniNodeKind.STATEMENT,
                    key="AutoAcquireEnemiesWhenIdle",
                    value="Yes",
                ),
            ),
        ),
    )
    assert inserted_path == (3, 1)
    assert session.snapshot_at((3, 1)).delimiter == "Behavior"
    removed = session.remove_node((3, 1))
    assert removed.delimiter == "Behavior"

    # Same-parent downward and upward moves inside Object.
    down_path = session.move_node((3, 0), (3,), 3)
    assert down_path == (3, 2)
    assert session.snapshot_at((3, 2)).kind is IniNodeKind.STATEMENT

    up_path = session.move_node((3, 2), (3,), 0)
    assert up_path == (3, 0)
    assert session.snapshot_at((3, 0)).key == "CustomFlag"

    # Cross-parent move when target parent sits AFTER source parent in root.
    two = IniDocumentSession.from_bytes(
        "two.ini",
        (
            b"Object First\n"
            b"    Body = ActiveBody ModuleTag_01\n"
            b"    End\n"
            b"End\n"
            b"Object Second\n"
            b"End\n"
        ),
    )
    moved = two.move_node((0, 0), (1,), 0)
    assert moved == (1, 0)
    assert two.snapshot_at((1, 0)).delimiter == "Body"

    # Earlier root sibling shift keeps moved target path consistent.
    root_shift = two.move_node((0,), (1,), 0)
    assert root_shift == (0, 0)

    # Reject out-of-range snapshot/move paths cleanly.
    with pytest.raises(IniValidationError):
        session.snapshot_at((99,))
    with pytest.raises(IniValidationError):
        session.remove_node(())
    with pytest.raises(IniValidationError):
        session.move_node((3,), (3, 1), 0)


def test_build_ini_preview_snapshot_normal_and_truncated() -> None:
    raw = _sample_ini_bytes()
    full_snap = build_ini_preview_snapshot(
        "soldier.ini",
        raw,
        truncated=False,
        options=IniFormatOptionsSpec.canonical(),
    )
    assert full_snap.truncated is False
    assert full_snap.block_count >= 3
    assert full_snap.include_count == 1
    assert full_snap.define_count == 1
    assert full_snap.script_count == 1
    assert "Object GondorSoldier" in full_snap.formatted_text

    utf16_raw = "Object Big\r\nEnd\r\n".encode("utf-16-le")
    trunc_snap = build_ini_preview_snapshot(
        "big.ini", b"\xff\xfe" + utf16_raw, truncated=True
    )
    assert trunc_snap.truncated is True
    assert trunc_snap.source_encoding == "utf-16-le"
    assert trunc_snap.diagnostics == ()
    assert trunc_snap.block_count == 0

    trunc_bom = build_ini_preview_snapshot(
        "bom.ini",
        b"\xef\xbb\xbfObject A\nEnd\n",
        truncated=True,
    )
    assert trunc_bom.source_encoding == "utf-8-sig"
    trunc_be = build_ini_preview_snapshot(
        "be.ini",
        b"\xfe\xff" + "Object B\r\nEnd\r\n".encode("utf-16-be"),
        truncated=True,
    )
    assert trunc_be.source_encoding == "utf-16-be"

    oversized = b"x" * (MAX_INI_FILE_SIZE + 1)
    with pytest.raises(IniSecurityForgeError):
        IniDocumentSession.from_bytes("huge.ini", oversized)
