"""
@file tests/core/test_ini_schema.py
@brief Unit tests for pure-Python INI schema delimiter lookup and move validation.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lotm.ini import MAX_INI_DEPTH, ChildDelimiterSpec

from lotm_forge.core.ini_document import IniDocumentSession
from lotm_forge.core.ini_schema import (
    AllowedDelimiterSpec,
    IniSchemaValidator,
    parse_allowed_delimiter_token,
)


@dataclass
class _StubNode:
    """Minimal pure-Python node implementing SchemaTreeNodeProtocol."""

    kind: str
    delimiter: str = ""
    children: list[_StubNode] = field(default_factory=list)


def _sample_object_session() -> IniDocumentSession:
    raw = (
        b"Object GondorSoldier\n"
        b"    DisplayName = OBJECT:GondorSoldier\n"
        b"    Draw = W3DModelDraw ModuleTag_01\n"
        b"        DefaultModelConditionState\n"
        b"            Model = GUSoldier_SKN\n"
        b"        End\n"
        b"    End\n"
        b"    Body = ActiveBody ModuleTag_02\n"
        b"        MaxHealth = 200\n"
        b"    End\n"
        b"End\n"
    )
    return IniDocumentSession.from_bytes("object.ini", raw)


def test_parse_allowed_delimiter_token_handles_all_syntaxes() -> None:
    assert parse_allowed_delimiter_token("Object") == AllowedDelimiterSpec(
        raw_token="Object",
        delimiter="Object",
        expects_equals=False,
        is_structured_value=False,
    )
    assert parse_allowed_delimiter_token("Draw =") == AllowedDelimiterSpec(
        raw_token="Draw =",
        delimiter="Draw",
        expects_equals=True,
        is_structured_value=False,
    )
    assert parse_allowed_delimiter_token("= FCurve") == AllowedDelimiterSpec(
        raw_token="= FCurve",
        delimiter="FCurve",
        expects_equals=True,
        is_structured_value=True,
    )
    assert parse_allowed_delimiter_token("   ") == AllowedDelimiterSpec(
        raw_token="   ",
        delimiter="",
        expects_equals=False,
        is_structured_value=False,
    )


def test_allowed_child_delimiters_and_specs_cover_edge_cases() -> None:
    session = _sample_object_session()
    validator = IniSchemaValidator()

    assert session.active_group is not None
    assert (
        validator.allowed_child_delimiters(
            session.delimiters,
            None,
            (),
            session.tree_root,
        )
        == ()
    )
    assert (
        validator.allowed_child_delimiters(
            session.delimiters,
            999,
            (),
            session.tree_root,
        )
        == ()
    )
    assert (
        validator.allowed_child_delimiters(
            session.delimiters,
            session.active_group,
            (99,),
            session.tree_root,
        )
        == ()
    )
    # Non-block parent (DisplayName statement inside Object).
    assert (
        validator.allowed_child_delimiters(
            session.delimiters,
            session.active_group,
            (0, 0),
            session.tree_root,
        )
        == ()
    )
    # Document root with start_level exceeding schema depth yields empty.
    assert (
        validator.allowed_child_delimiters(
            session.delimiters,
            session.active_group,
            (),
            session.tree_root,
            start_level=99,
        )
        == ()
    )

    root_specs = validator.allowed_child_specs(
        session.delimiters,
        session.active_group,
        (),
        session.tree_root,
    )
    assert any(spec.delimiter.lower() == "object" for spec in root_specs)

    object_specs = validator.allowed_child_specs(
        session.delimiters,
        session.active_group,
        (0,),
        session.tree_root,
    )
    assert any(
        spec.delimiter == "Draw" and spec.expects_equals for spec in object_specs
    )

    # Edge cases delegate cleanly to native allowed_child_specs.
    assert (
        validator.allowed_child_specs(
            session.delimiters,
            None,
            (),
            session.tree_root,
        )
        == ()
    )
    assert (
        validator.allowed_child_specs(
            session.delimiters,
            session.active_group,
            (99,),
            session.tree_root,
        )
        == ()
    )
    assert (
        validator.allowed_child_specs(
            session.delimiters,
            session.active_group,
            (0, 0),
            session.tree_root,
        )
        == ()
    )
    assert (
        validator.allowed_child_specs(
            session.delimiters,
            session.active_group,
            (),
            session.tree_root,
            start_level=99,
        )
        == ()
    )

    # Native parity check on L0, .inc start_level, and nested block.
    def _spec_fields(
        spec: AllowedDelimiterSpec | ChildDelimiterSpec,
    ) -> tuple[str, str, bool, bool]:
        return (
            spec.raw_token,
            spec.delimiter,
            spec.expects_equals,
            spec.is_structured_value,
        )

    group = session.delimiters[session.active_group]
    assert tuple(_spec_fields(s) for s in root_specs) == tuple(
        _spec_fields(s) for s in group.allowed_child_specs(None, level=0)
    )
    inc_specs = validator.allowed_child_specs(
        session.delimiters,
        session.active_group,
        (),
        session.tree_root,
        start_level=1,
    )
    schema_lvl = group.first_schema_index_for_depth(1)
    assert tuple(_spec_fields(s) for s in inc_specs) == tuple(
        _spec_fields(s) for s in group.allowed_child_specs(None, level=schema_lvl)
    )
    assert tuple(_spec_fields(s) for s in object_specs) == tuple(
        _spec_fields(s) for s in group.allowed_child_specs("Object")
    )


def test_validate_move_structural_and_depth_rejections() -> None:
    session = _sample_object_session()
    validator = IniSchemaValidator()

    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (),
            (),
            0,
        )
        == "Cannot move the document root."
    )
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (99,),
            (),
            0,
        )
        == "Source node does not exist."
    )
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0,),
            (99,),
            0,
        )
        == "Target parent container does not exist."
    )
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0, 1),
            (0, 0),
            0,
        )
        == "Target parent is not a container block."
    )
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0,),
            (),
            -1,
        )
        == "Target insertion row is out of bounds."
    )
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0,),
            (),
            5,
        )
        == "Target insertion row is out of bounds."
    )
    assert "itself or one of its descendants" in (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0, 1),
            (0, 1, 0),
            0,
        )
        or ""
    )
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0, 1),
            (0,),
            1,
        )
        == "Item is already at the target position."
    )
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0, 1),
            (0,),
            2,
        )
        == "Item is already at the target position."
    )

    # Leaf statement move inside same Object is permitted without block schema check.
    assert (
        validator.validate_move(
            session.delimiters,
            session.active_group,
            session.tree_root,
            (0, 0),
            (0,),
            3,
        )
        is None
    )

    # Synthetic tree pushing depth past MAX_INI_DEPTH via block and script children.
    deep_chain = _StubNode("block", "Leaf")
    target_tree = _StubNode("root", children=[deep_chain, _StubNode("statement")])
    current = target_tree
    for _ in range(MAX_INI_DEPTH):
        nested = _StubNode("block", "Custom")
        current.children.append(nested)
        current = nested
    deep_path = (0,)
    deep_parent = (2,) + (0,) * (MAX_INI_DEPTH - 1)
    assert f"maximum INI nesting depth of {MAX_INI_DEPTH}" in (
        validator.validate_move(
            (),
            None,
            target_tree,
            deep_path,
            deep_parent,
            0,
        )
        or ""
    )
    script_node = _StubNode("script")
    shallow_tree = _StubNode(
        "root", children=[_StubNode("block", "Container"), script_node]
    )
    assert f"maximum INI nesting depth of {MAX_INI_DEPTH}" in (
        validator.validate_move(
            (),
            None,
            shallow_tree,
            (1,),
            (0,),
            0,
            start_level=MAX_INI_DEPTH - 1,
        )
        or ""
    )
    # Unrecognized custom mod allows block moves within depth bounds.
    custom_tree = _StubNode(
        "root",
        children=[_StubNode("block", "CustomA"), _StubNode("block", "CustomB")],
    )
    assert validator.validate_move((), None, custom_tree, (0,), (1,), 0) is None


def test_validate_move_schema_nesting_and_optional_wrappers() -> None:
    session = _sample_object_session()
    validator = IniSchemaValidator()

    # Draw cannot move to document root.
    root_err = validator.validate_move(
        session.delimiters,
        session.active_group,
        session.tree_root,
        (0, 1),
        (),
        1,
    )
    assert root_err is not None
    assert "not allowed at the document root" in root_err

    # Object can move at root (duplicate second Object first to avoid same-row no-op).
    two_objects = IniDocumentSession.from_bytes(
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
    assert (
        validator.validate_move(
            two_objects.delimiters,
            two_objects.active_group,
            two_objects.tree_root,
            (1,),
            (),
            0,
        )
        is None
    )

    # Moving Body (child of Second) into First is valid per schema.
    assert (
        validator.validate_move(
            two_objects.delimiters,
            two_objects.active_group,
            two_objects.tree_root,
            (1, 0),
            (0,),
            0,
        )
        is None
    )

    # Stacking AddModule inside ReplaceModule is rejected.
    child_ext = IniDocumentSession.from_bytes(
        "child.ini",
        (
            b"ChildObject SubHero BaseHero\n"
            b"    AddModule ModuleTag_A\n"
            b"    End\n"
            b"    ReplaceModule ModuleTag_B\n"
            b"    End\n"
            b"End\n"
        ),
    )
    stack_err = validator.validate_move(
        child_ext.delimiters,
        child_ext.active_group,
        child_ext.tree_root,
        (0, 0),
        (0, 1),
        0,
    )
    assert stack_err is not None
    assert "cannot be stacked" in stack_err

    # Nesting Object inside Body violates DelimiterGroup.can_nest.
    nest_err = validator.validate_move(
        two_objects.delimiters,
        two_objects.active_group,
        two_objects.tree_root,
        (0,),
        (1, 0),
        0,
    )
    assert nest_err is not None
    assert "cannot be nested" in nest_err
