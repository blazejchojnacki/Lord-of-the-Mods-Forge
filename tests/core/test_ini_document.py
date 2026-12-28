"""
@file tests/core/test_ini_document.py
@brief Unit tests for format options, encoding helpers, and IniDocumentSession.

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
from lotm.ini import MAX_INI_FILE_SIZE

from lotm_forge.core.errors import (
    IniError,
    IniIOError,
    IniSecurityForgeError,
    IniValidationError,
)
from lotm_forge.core.format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    detect_baseline_line_ending,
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

    # Native source_line_ending, has_bom, and default to_bytes() BOM preservation.
    utf16_le_doc = IniDocumentSession.from_bytes(
        "le.ini",
        b"\xff\xfe" + "Object A\r\n    Key = 1\r\nEnd\r\n".encode("utf-16-le"),
    )
    assert utf16_le_doc.has_bom is True
    assert utf16_le_doc.line_ending == "\r\n"
    utf16_le_bytes, warn_le = utf16_le_doc.serialize_bytes()
    assert warn_le is None
    assert utf16_le_bytes.startswith(b"\xff\xfe")
    assert utf16_le_bytes.decode("utf-16").startswith("Object A\r\n")

    utf16_be_doc = IniDocumentSession.from_bytes(
        "be.ini",
        b"\xfe\xff" + "Object A\r\n    Key = 1\r\nEnd\r\n".encode("utf-16-be"),
    )
    assert utf16_be_doc.has_bom is True
    utf16_be_bytes, warn_be = utf16_be_doc.serialize_bytes()
    assert warn_be is None
    assert utf16_be_bytes.startswith(b"\xfe\xff")

    bom_doc = IniDocumentSession.from_bytes(
        "bom.ini",
        b"\xef\xbb\xbfObject A\n    Key = 1\nEnd\n",
    )
    assert bom_doc.has_bom is True
    assert bom_doc.line_ending == "\n"
    bom_bytes, warn_bom = bom_doc.serialize_bytes()
    assert warn_bom is None
    assert bom_bytes.startswith(b"\xef\xbb\xbf")

    # BOM sniffing and LookupError fallback in detect_baseline_line_ending().
    assert (
        detect_baseline_line_ending(
            b"\xff\xfe" + "Object A\r\nEnd\r\n".encode("utf-16-le"),
            "utf-8",
        )
        == "\r\n"
    )
    assert detect_baseline_line_ending(b"A\r\nB\r\n", "bogus-codec-xyz") == "\r\n"

    lf_override, warn_lf = utf16_le_doc.serialize_bytes(
        encoding="utf-8",
        line_ending="\n",
    )
    assert warn_lf is None
    assert b"\r\n" not in lf_override

    cp_doc = IniDocumentSession.from_bytes(
        "cp.ini",
        "Object Hero\r\n    DisplayName = Glorfindel\r\nEnd\r\n".encode("cp1252"),
    )
    assert cp_doc.has_bom is False
    cp_doc.edit_statement(
        (0, 0),
        key="DisplayName",
        value="Glorfindel \u2605",
        has_equals=True,
    )
    fallback_bytes, warn_cp = cp_doc.serialize_bytes(encoding="cp1252")
    assert warn_cp is not None
    assert "cp1252" in warn_cp
    assert "Glorfindel \u2605".encode("utf-8") in fallback_bytes

    with pytest.raises(IniValidationError):
        cp_doc.serialize_bytes(encoding="not-a-real-codec-xyz")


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

    class _FakeHandle:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def fileno(self) -> int:
            return 42

        def read(self, _size: int = -1) -> bytes:
            raise AssertionError("read must not be called for oversized files")

    monkeypatch.setattr(Path, "open", lambda _self, *_a, **_kw: _FakeHandle())
    monkeypatch.setattr(os, "fstat", lambda _fd: _FakeStat())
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


def test_ini_session_validate_move_native_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = IniDocumentSession.from_bytes(
        "two.ini",
        (
            b"Object First\nEnd\n"
            b"Object Second\n"
            b"    Body = ActiveBody ModuleTag_01\n"
            b"        MaxHealth = 100\n"
            b"    End\n"
            b"End\n"
        ),
    )

    # Structural rejections handled before native call.
    assert session.validate_move((), (), 0) == "Cannot move the document root."
    assert session.validate_move((99,), (), 0) == "Source node does not exist."
    assert (
        session.validate_move((0,), (99,), 0)
        == "Target parent container does not exist or is not a block."
    )
    assert (
        session.validate_move((0,), (1, 0, 0), 0)
        == "Target parent container does not exist or is not a block."
    )
    assert (
        session.validate_move((0,), (), -1) == "Target insertion row is out of bounds."
    )
    assert (
        session.validate_move((0,), (), 99) == "Target insertion row is out of bounds."
    )
    assert (
        session.validate_move((0,), (), 0) == "Item is already at the target position."
    )
    assert (
        session.validate_move((0,), (), 1) == "Item is already at the target position."
    )

    # Valid cross-block and root moves return None.
    assert session.validate_move((1,), (), 0) is None
    assert session.validate_move((1, 0), (0,), 0) is None

    # Schema-invalid and self-descendant moves delegate to native validate_move.
    root_err = session.validate_move((1, 0), (), 0)
    assert root_err is not None
    assert "not allowed" in root_err.lower()

    desc_err = session.validate_move((1,), (1, 0), 0)
    assert desc_err is not None
    assert "descendant" in desc_err.lower()

    # Optional-wrapper stacking delegates cleanly to native validate_move.
    wrapper_session = IniDocumentSession.from_bytes(
        "wrap.ini",
        (
            b"ChildObject SubHero BaseHero\n"
            b"    AddModule ModuleTag_A\n"
            b"    End\n"
            b"    ReplaceModule ModuleTag_B\n"
            b"    End\n"
            b"End\n"
        ),
    )
    wrap_err = wrapper_session.validate_move((0, 0), (0, 1), 0)
    assert wrap_err is not None

    real_doc = session._doc

    class _FailingValidateDoc:
        def __len__(self) -> int:
            return len(real_doc)

        def __getitem__(self, idx: int) -> object:
            return real_doc[idx]

        def validate_move(self, *_args: object) -> str | None:
            raise OSError("validate boom")

    with monkeypatch.context() as mp:
        mp.setattr(session, "_doc", _FailingValidateDoc())
        with pytest.raises(IniIOError, match=r"validate move in 'two\.ini'"):
            session.validate_move((1,), (), 0)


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


def test_ini_session_reclaim_retired_and_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_bytes = (
        b"Object HeroA\r\n    MaxHealth = 100\r\n    BuildCost = 200\r\nEnd\r\n"
    )
    session = IniDocumentSession.from_bytes("hero.ini", initial_bytes)
    assert session.tree_root.row == 0

    # Create retired StableVector slots and keep new_original_bytes=None.
    session.remove_node((0, 1))
    session.edit_statement((0, 0), key="MaxHealth", value="450", has_equals=True)
    doc_before_reclaim = session._doc

    session.reclaim_retired()
    assert session._doc is not doc_before_reclaim
    assert session.original_bytes == initial_bytes
    assert session.line_ending == "\r\n"
    assert session.snapshot_at((0, 0)).value == "450"
    assert len(session.tree_root.children[0].children) == 1

    # Passing new_original_bytes updates baseline bytes and line_ending.
    updated_baseline = b"Object HeroA\n    MaxHealth = 450\nEnd\n"
    doc_before_second = session._doc
    session.reclaim_retired(new_original_bytes=updated_baseline)
    assert session._doc is not doc_before_second
    assert session.original_bytes == updated_baseline
    assert str(session.line_ending) == "\n"
    assert session.snapshot_at((0, 0)).value == "450"

    # Error translation when C++ clone() fails.
    class _FailingCloneDoc:
        source_encoding = "utf-8"

        def clone(self) -> object:
            raise OSError("clone io failure")

    with monkeypatch.context() as mp:
        mp.setattr(session, "_doc", _FailingCloneDoc())
        with pytest.raises(IniIOError, match=r"compact 'hero\.ini'"):
            session.reclaim_retired()

    # clear() releases native AST nodes and empties the mirror tree.
    session.clear()
    assert len(session._doc) == 0
    assert session.tree_root.children == []
    assert session.tree_root.label == "hero.ini"
    assert session.render() == ""

    # Non-UTF-8 encoding survives native clone() inside reclaim_retired().
    cp_bytes = "Object Café\r\n    DisplayName = Élodie\r\nEnd\r\n".encode("cp1252")
    cp_session = IniDocumentSession.from_bytes("cp.ini", cp_bytes)
    assert cp_session.source_encoding == "cp1252"
    cp_session.reclaim_retired()
    assert cp_session.source_encoding == "cp1252"
    assert cp_session.line_ending == "\r\n"

    # UTF-16LE CRLF baseline bytes preserve CRLF even on a UTF-8 session.
    utf8_session = IniDocumentSession.from_bytes(
        "u8.ini",
        b"Object A\n    Key = 1\nEnd\n",
    )
    assert utf8_session.line_ending == "\n"
    utf16_crlf = b"\xff\xfe" + "Object A\r\n    Key = 1\r\nEnd\r\n".encode("utf-16-le")
    utf8_session.reclaim_retired(new_original_bytes=utf16_crlf)
    assert str(utf8_session.line_ending) == "\r\n"


def test_ini_session_preview_repair_leaves_live_session_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = b"Object UnclosedHero\r\n    MaxHealth = 500\r\n"
    session = IniDocumentSession.from_bytes("broken.ini", broken)
    live_root = session.tree_root
    live_render = session.render()
    live_diags = session.diagnostics()
    assert len(live_diags) >= 1

    expected_before, _warn = session.serialize_bytes()
    before_bytes, after_bytes, repairs = session.preview_repair(unsafe=False)
    assert before_bytes == expected_before
    assert after_bytes != before_bytes
    assert b"End" in after_bytes
    assert len(repairs) >= 1

    # Live session AST, rendered text, diagnostics, and mirror tree remain untouched.
    assert session.render() == live_render
    assert session.tree_root is live_root
    assert session.diagnostics() == live_diags
    assert "End" not in session.render()

    clean = IniDocumentSession.from_bytes("clean.ini", b"Object Ok\nEnd\n")
    c_before, c_after, c_repairs = clean.preview_repair(unsafe=False)
    assert c_before == c_after
    assert c_repairs == ()

    # Non-UTF-8 encoding survives native clone() inside preview_repair().
    cp_broken = "Object Café\r\n    DisplayName = Élodie\r\n".encode("cp1252")
    cp_broken_session = IniDocumentSession.from_bytes("cp_broken.ini", cp_broken)
    assert cp_broken_session.source_encoding == "cp1252"
    cp_before, cp_after, cp_repairs = cp_broken_session.preview_repair(unsafe=False)
    assert len(cp_repairs) >= 1
    assert b"End" in cp_after
    assert cp_before.decode("cp1252")
    assert cp_after.decode("cp1252")
    assert cp_broken_session.source_encoding == "cp1252"

    # Error translation when clone() or cloned_doc.repair() raises.
    class _FailingRepairClone:
        def repair(self, *, unsafe: bool = False) -> list[object]:
            raise RuntimeError(f"repair boom unsafe={unsafe}")

    class _ProxyCloneDoc:
        def __init__(self, real_doc: object) -> None:
            self._real = real_doc

        def __getattr__(self, name: str) -> object:
            return getattr(self._real, name)

        def clone(self) -> _FailingRepairClone:
            return _FailingRepairClone()

    with monkeypatch.context() as mp:
        mp.setattr(session, "_doc", _ProxyCloneDoc(session._doc))
        with pytest.raises(IniError, match=r"repair 'broken\.ini'"):
            session.preview_repair(unsafe=True)


def test_ini_session_additional_edge_and_error_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = IniDocumentSession.from_bytes(
        "edge.ini",
        b"#define HP 10\nObject Unit\n    MaxHealth = HP\nEnd\n",
    )

    # _ast_from_snapshot STATEMENT with text="" and has_equals=True.
    inserted = session.insert_node(
        (1,),
        1,
        IniNodeSnapshot(
            IniNodeKind.STATEMENT,
            key="BuildCost",
            value="150",
            has_equals=True,
        ),
    )
    assert session.snapshot_at(inserted).key == "BuildCost"
    assert session.snapshot_at(inserted).value == "150"

    # Container resolution errors: out-of-bounds parent and non-block parent.
    with pytest.raises(IniValidationError, match="out of bounds"):
        session.snapshot_at((99, 0))
    with pytest.raises(IniValidationError, match="not a container block"):
        session.snapshot_at((0, 0))

    # reload_from_bytes size limit and parse error translation.
    with pytest.raises(IniSecurityForgeError):
        session.reload_from_bytes(b"x" * (MAX_INI_FILE_SIZE + 1))

    with monkeypatch.context() as mp:
        mp.setattr(
            "lotm_forge.core.ini_document.parse_ini",
            lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad ini")),
        )
        with pytest.raises(IniValidationError, match=r"reload 'edge\.ini'"):
            session.reload_from_bytes(b"Object A\nEnd\n")
