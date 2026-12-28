"""
@file src/lotm_forge/core/ini_schema.py
@brief Pure-Python SAGE INI/INC schema nesting validator over DelimiterGroup.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from lotm.ini import MAX_INI_DEPTH, DelimiterGroup

type NodePath = tuple[int, ...]


class SchemaTreeNodeProtocol(Protocol):
    """Structural interface expected from nodes in an INI mirror tree."""

    @property
    def kind(self) -> str:
        """Node kind identifier (``"block"``, ``"script"``, etc.)."""
        ...

    @property
    def delimiter(self) -> str:
        """Block delimiter name for block nodes, or empty string otherwise."""
        ...

    @property
    def children(self) -> Sequence[SchemaTreeNodeProtocol]:
        """Ordered child nodes owned by this tree item."""
        ...


@dataclass(frozen=True, slots=True)
class AllowedDelimiterSpec:
    """
    Parsed schema token from `DelimiterGroup.allowed_children()`.

    Attributes
    ----------
    raw_token : str
        Original token returned by `lotm.ini.DelimiterGroup.allowed_children()`.
    delimiter : str
        Clean delimiter keyword (with leading ``"= "`` or trailing ``" ="`` removed).
    expects_equals : bool
        Whether the delimiter canonically uses an ``=`` separator.
    is_structured_value : bool
        Whether the token is a ``<property> = <Delimiter>`` rule (e.g., ``"= FCurve"``).
    """

    raw_token: str
    delimiter: str
    expects_equals: bool
    is_structured_value: bool


def parse_allowed_delimiter_token(raw_token: str) -> AllowedDelimiterSpec:
    """
    Parse a token returned by `DelimiterGroup.allowed_children()` into metadata.

    Parameters
    ----------
    raw_token : str
        Schema token (e.g., ``"Object"``, ``"Draw ="``, or ``"= FCurve"``).

    Returns
    -------
    AllowedDelimiterSpec
        Normalized delimiter name and equals-syntax metadata.

    Examples
    --------
    >>> spec = parse_allowed_delimiter_token("Draw =")
    >>> (spec.delimiter, spec.expects_equals, spec.is_structured_value)
    ('Draw', True, False)
    >>> fcurve = parse_allowed_delimiter_token("= FCurve")
    >>> (fcurve.delimiter, fcurve.expects_equals, fcurve.is_structured_value)
    ('FCurve', True, True)
    """
    cleaned = raw_token.strip()
    if cleaned.startswith("= "):
        delimiter = cleaned[2:].strip().split(maxsplit=1)[0]
        return AllowedDelimiterSpec(
            raw_token=raw_token,
            delimiter=delimiter,
            expects_equals=True,
            is_structured_value=True,
        )
    if cleaned.endswith(" ="):
        delimiter = cleaned[:-2].strip().split(maxsplit=1)[0]
        return AllowedDelimiterSpec(
            raw_token=raw_token,
            delimiter=delimiter,
            expects_equals=True,
            is_structured_value=False,
        )
    delimiter = cleaned.split(maxsplit=1)[0] if cleaned else ""
    return AllowedDelimiterSpec(
        raw_token=raw_token,
        delimiter=delimiter,
        expects_equals=False,
        is_structured_value=False,
    )


def _resolve_active_group(
    doc_delimiters: Sequence[DelimiterGroup],
    active_group: int | None,
) -> DelimiterGroup | None:
    """Return the active DelimiterGroup when valid, or None for custom/unmatched."""
    if active_group is None or not doc_delimiters:
        return None
    if 0 <= active_group < len(doc_delimiters):
        return doc_delimiters[active_group]
    return None


def _resolve_node(
    tree: SchemaTreeNodeProtocol,
    path: NodePath,
) -> SchemaTreeNodeProtocol | None:
    """Walk `tree` along `path`, returning None if any index is out of range."""
    current = tree
    for index in path:
        if index < 0 or index >= len(current.children):
            return None
        current = current.children[index]
    return current


def _subtree_height(node: SchemaTreeNodeProtocol) -> int:
    """Return block-nesting depth contributed by `node` and its subtree."""
    if node.kind == "block":
        child_max = max((_subtree_height(child) for child in node.children), default=0)
        return 1 + child_max
    if node.kind == "script":
        return 1
    return 0


def _optional_wrapper_delimiters(group: DelimiterGroup) -> frozenset[str]:
    """Return lowercase delimiter names marked as optional wrappers on `group`."""
    wrappers: set[str] = set()
    for level_idx in group.optional_levels:
        if 0 <= level_idx < len(group):
            for spec in group.allowed_child_specs(None, level=level_idx):
                if spec.is_optional_wrapper and spec.delimiter:
                    wrappers.add(spec.delimiter.lower())
    return frozenset(wrappers)


class IniSchemaValidator:
    """
    Validates allowed child blocks and AST drag-and-drop moves against `lotm.ini`
    `DelimiterGroup` schemas and `MAX_INI_DEPTH`.
    """

    def allowed_child_delimiters(
        self,
        doc_delimiters: Sequence[DelimiterGroup],
        active_group: int | None,
        parent_path: NodePath,
        tree: SchemaTreeNodeProtocol,
        *,
        start_level: int = 0,
    ) -> tuple[str, ...]:
        """
        Return raw schema delimiter tokens permitted inside `parent_path`.

        Parameters
        ----------
        doc_delimiters : Sequence[lotm.ini.DelimiterGroup]
            Schema groups associated with the document.
        active_group : int | None
            Index of the active `DelimiterGroup` in `doc_delimiters`, or ``None``.
        parent_path : NodePath
            Index path to the parent container (``()`` for document root).
        tree : SchemaTreeNodeProtocol
            Root node of the pure-Python INI mirror tree.
        start_level : int, default=0
            Starting logical depth of the document (non-zero for ``.inc`` fragments).

        Returns
        -------
        tuple[str, ...]
            Permitted raw delimiter tokens, or ``()`` if no built-in schema is
            active or the parent is not a container.
        """
        group = _resolve_active_group(doc_delimiters, active_group)
        if group is None:
            return ()

        parent_node = _resolve_node(tree, parent_path)
        if parent_node is None:
            return ()

        if parent_path == ():
            schema_level = group.first_schema_index_for_depth(max(0, start_level))
            if schema_level >= len(group):
                return ()
            return tuple(group.allowed_children(None, level=schema_level))

        if parent_node.kind != "block":
            return ()
        return tuple(group.allowed_children(parent_node.delimiter))

    def allowed_child_specs(
        self,
        doc_delimiters: Sequence[DelimiterGroup],
        active_group: int | None,
        parent_path: NodePath,
        tree: SchemaTreeNodeProtocol,
        *,
        start_level: int = 0,
    ) -> tuple[AllowedDelimiterSpec, ...]:
        """
        Return parsed `AllowedDelimiterSpec` records permitted inside `parent_path`.

        Parameters
        ----------
        doc_delimiters : Sequence[lotm.ini.DelimiterGroup]
            Schema groups associated with the document.
        active_group : int | None
            Index of the active `DelimiterGroup`, or ``None``.
        parent_path : NodePath
            Index path to the parent container (``()`` for document root).
        tree : SchemaTreeNodeProtocol
            Root node of the pure-Python INI mirror tree.
        start_level : int, default=0
            Starting logical depth of the document.

        Returns
        -------
        tuple[AllowedDelimiterSpec, ...]
            Parsed child block delimiter specifications.
        """
        group = _resolve_active_group(doc_delimiters, active_group)
        if group is None:
            return ()

        parent_node = _resolve_node(tree, parent_path)
        if parent_node is None:
            return ()

        if parent_path == ():
            schema_level = group.first_schema_index_for_depth(max(0, start_level))
            if schema_level >= len(group):
                return ()
            native_specs = group.allowed_child_specs(None, level=schema_level)
        else:
            if parent_node.kind != "block":
                return ()
            native_specs = group.allowed_child_specs(parent_node.delimiter)

        return tuple(
            AllowedDelimiterSpec(
                raw_token=spec.raw_token,
                delimiter=spec.delimiter,
                expects_equals=spec.expects_equals,
                is_structured_value=spec.is_structured_value,
            )
            for spec in native_specs
        )

    def validate_move(
        self,
        doc_delimiters: Sequence[DelimiterGroup],
        active_group: int | None,
        tree: SchemaTreeNodeProtocol,
        source_path: NodePath,
        target_parent_path: NodePath,
        target_row: int,
        *,
        start_level: int = 0,
    ) -> str | None:
        """
        Validate moving a node at `source_path` to `(target_parent_path, target_row)`.

        Parameters
        ----------
        doc_delimiters : Sequence[lotm.ini.DelimiterGroup]
            Schema groups detected on the document.
        active_group : int | None
            Index of the active schema group, or ``None`` for unrecognized mods.
        tree : SchemaTreeNodeProtocol
            Root node of the pure-Python INI mirror tree.
        source_path : NodePath
            Non-empty `NodePath` of the node being moved.
        target_parent_path : NodePath
            `NodePath` of the destination parent container (``()`` for root).
        target_row : int
            Pre-removal insertion index inside `target_parent_path`.
        start_level : int, default=0
            Starting logical depth of the document (``> 0`` for ``.inc`` fragments).

        Returns
        -------
        str | None
            Human-readable rejection reason if invalid, or ``None`` if permitted.
        """
        if not source_path:
            return "Cannot move the document root."

        source_node = _resolve_node(tree, source_path)
        if source_node is None:
            return "Source node does not exist."

        target_parent = _resolve_node(tree, target_parent_path)
        if target_parent is None:
            return "Target parent container does not exist."
        if target_parent_path != () and target_parent.kind != "block":
            return "Target parent is not a container block."

        if target_row < 0 or target_row > len(target_parent.children):
            return "Target insertion row is out of bounds."

        if (
            len(target_parent_path) >= len(source_path)
            and target_parent_path[: len(source_path)] == source_path
        ):
            return "Cannot move a block into itself or one of its descendants."

        source_parent_path = source_path[:-1]
        source_row = source_path[-1]
        if target_parent_path == source_parent_path and target_row in (
            source_row,
            source_row + 1,
        ):
            return "Item is already at the target position."

        total_depth = (
            max(0, start_level)
            + len(target_parent_path)
            + _subtree_height(
                source_node,
            )
        )
        if total_depth > MAX_INI_DEPTH:
            return (
                f"Move would exceed the maximum INI nesting depth of {MAX_INI_DEPTH}."
            )

        if source_node.kind != "block":
            return None

        group = _resolve_active_group(doc_delimiters, active_group)
        if group is None:
            return None

        if target_parent_path == ():
            allowed_root = self.allowed_child_specs(
                doc_delimiters,
                active_group,
                (),
                tree,
                start_level=start_level,
            )
            allowed_names = {spec.delimiter.lower() for spec in allowed_root}
            if source_node.delimiter.lower() not in allowed_names:
                schema_label = group.name or "active"
                return (
                    f"Block '{source_node.delimiter}' is not allowed at the "
                    f"document root of schema '{schema_label}'."
                )
            return None

        optional_wrappers = _optional_wrapper_delimiters(group)
        parent_lower = target_parent.delimiter.lower()
        child_lower = source_node.delimiter.lower()
        if parent_lower in optional_wrappers and child_lower in optional_wrappers:
            return (
                f"Optional module wrapper '{source_node.delimiter}' cannot be "
                f"stacked inside '{target_parent.delimiter}'."
            )

        if not group.can_nest(target_parent.delimiter, source_node.delimiter):
            return (
                f"Block '{source_node.delimiter}' cannot be nested inside "
                f"'{target_parent.delimiter}'."
            )

        return None


__all__ = [
    "AllowedDelimiterSpec",
    "IniSchemaValidator",
    "NodePath",
    "SchemaTreeNodeProtocol",
    "parse_allowed_delimiter_token",
]
