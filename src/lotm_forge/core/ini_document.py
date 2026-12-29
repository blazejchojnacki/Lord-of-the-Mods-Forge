"""
@file src/lotm_forge/core/ini_document.py
@brief Pure-Python INI/INC AST session facade wrapping lotm.ini.ConstructFile.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from lotm.ini import (
    DEFAULT_END,
    MAX_INI_FILE_SIZE,
    AstNode,
    CommentNode,
    ConstructFile,
    ConstructLevel,
    DefineNode,
    DelimiterGroup,
    IncludeNode,
    IniDiagnostic,
    ScriptNode,
    StatementNode,
    parse_ini,
)

from .errors import (
    IniIOError,
    IniSecurityForgeError,
    IniValidationError,
    raise_translated_ini_error,
)
from .format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    LineEnding,
    detect_baseline_line_ending,
    normalize_line_ending,
)
from .ini_schema import NodePath
from .paths import read_bounded_disk_bytes


class IniNodeKind(StrEnum):
    """Node classification inside the pure-Python INI mirror tree."""

    BLOCK = "block"
    STATEMENT = "statement"
    INCLUDE = "include"
    DEFINE = "define"
    SCRIPT = "script"
    COMMENT = "comment"


@dataclass(frozen=True, slots=True)
class IniDiagnosticInfo:
    """
    Immutable diagnostic snapshot converted from `lotm.ini.IniDiagnostic`.

    Attributes
    ----------
    message : str
        Human-readable diagnostic description.
    severity : str
        Severity level (``"error"`` or ``"warning"``).
    line : int
        1-based source line number (``0`` for synthetic nodes).
    column : int
        1-based source column number.
    code : str
        Machine-readable diagnostic code (e.g., ``"unclosed-block"``).
    """

    message: str
    severity: str
    line: int
    column: int
    code: str


@dataclass(frozen=True, slots=True)
class IniNodeSnapshot:
    """
    Immutable snapshot of an INI/INC AST node for undo commands and inspectors.

    Attributes
    ----------
    kind : IniNodeKind
        Node classification (`BLOCK`, `STATEMENT`, `INCLUDE`, `DEFINE`, `SCRIPT`,
        or `COMMENT`).
    property : str, default=""
        Structured-value property name (``"Draw"`` / ``"LOD"``) for blocks.
    delimiter : str, default=""
        Block delimiter keyword (e.g., ``"Object"``, ``"W3DHordeModelDraw"``).
    has_equals : bool, default=False
        Whether a block or statement header uses an ``=`` separator.
    args : tuple[str, ...], default=()
        Ordered block header arguments.
    expects_equals : bool, default=False
        Whether the schema expects ``=`` for this block delimiter.
    expected_arity : str, default=""
        Expected header argument arity name (``"zero"``, ``"one"``, ``"two"``,
        ``"any"``), or ``""`` for non-block nodes.
    key : str, default=""
        Statement left-hand key (or full text when no ``=`` is present).
    value : str, default=""
        Statement right-hand value.
    text : str, default=""
        Raw node text for statements, defines, or comments.
    raw_path : str, default=""
        Raw path literal for `#include` nodes.
    clean_path : str, default=""
        Unquoted `#include` path.
    name : str, default=""
        Opening keyword for `ScriptNode` (typically ``"BeginScript"``).
    identifier : str, default=""
        Optional script identifier for `ScriptNode`.
    content : tuple[str, ...], default=()
        Script body lines for `ScriptNode`.
    comment : str, default=""
        Preceding or inline comment associated with the node.
    header_comment : str, default=""
        Inline comment on a block or script header line.
    end_token : str, default=""
        Closing keyword (e.g., ``"End"`` or ``"EndScript"``).
    end_comment : str, default=""
        Inline comment on the closing keyword line.
    source_line : int, default=0
        1-based starting line number from the last parse.
    source_end_line : int, default=0
        1-based closing line number for blocks, scripts, or comments.
    children : tuple[IniNodeSnapshot, ...], default=()
        Recursive child snapshots for `BLOCK` nodes.
    """

    kind: IniNodeKind
    property: str = ""
    delimiter: str = ""
    has_equals: bool = False
    args: tuple[str, ...] = ()
    expects_equals: bool = False
    expected_arity: str = ""
    key: str = ""
    value: str = ""
    text: str = ""
    raw_path: str = ""
    clean_path: str = ""
    name: str = ""
    identifier: str = ""
    content: tuple[str, ...] = ()
    comment: str = ""
    header_comment: str = ""
    end_token: str = ""
    end_comment: str = ""
    source_line: int = 0
    source_end_line: int = 0
    children: tuple[IniNodeSnapshot, ...] = ()


class IniTreeItem:
    """
    Pure-Python mirror tree node backed by strong Python parent/child references.

    Parameters
    ----------
    kind : IniNodeKind
        Node classification (`BLOCK` for root and block items).
    label : str
        Primary display label shown in the AST outline column.
    detail : str, default=""
        Secondary summary shown in the AST detail/value column.
    property : str, default=""
        Optional block property prefix.
    delimiter : str, default=""
        Block delimiter keyword (empty for non-blocks).
    has_equals : bool, default=False
        Whether the header/statement uses ``=``.
    args : tuple[str, ...], default=()
        Block header arguments.
    source_line : int, default=0
        1-based source line number.
    parent : IniTreeItem | None, default=None
        Parent item in the mirror tree (``None`` for the root).
    """

    __slots__ = (
        "args",
        "children",
        "delimiter",
        "detail",
        "has_equals",
        "kind",
        "label",
        "parent",
        "property",
        "source_line",
    )

    def __init__(
        self,
        kind: IniNodeKind,
        label: str,
        *,
        detail: str = "",
        property: str = "",
        delimiter: str = "",
        has_equals: bool = False,
        args: tuple[str, ...] = (),
        source_line: int = 0,
        parent: IniTreeItem | None = None,
    ) -> None:
        self.kind = kind
        self.label = label
        self.detail = detail
        self.property = property
        self.delimiter = delimiter
        self.has_equals = has_equals
        self.args = args
        self.source_line = source_line
        self.parent = parent
        self.children: list[IniTreeItem] = []

    @property
    def row(self) -> int:
        """Zero-based index of this item inside its parent's children."""
        if self.parent is None:
            return 0
        return self.parent.children.index(self)

    def node_path(self) -> NodePath:
        """Return the tuple of child indices from the root down to this item."""
        indices: list[int] = []
        current: IniTreeItem | None = self
        while current is not None and current.parent is not None:
            indices.append(current.row)
            current = current.parent
        indices.reverse()
        return tuple(indices)


@dataclass(frozen=True, slots=True)
class IniPreviewSnapshot:
    """
    Immutable parsed summary and text payloads for `IniPreviewWidget`.

    Attributes
    ----------
    file_name : str
        Filename or virtual archive entry name.
    schemas : tuple[str, ...]
        Detected PascalCase `DelimiterGroup.name` values.
    start_level : int
        Detected starting logical depth (non-zero for ``.inc`` fragments).
    block_count : int
        Total number of `ConstructLevel` blocks in the document.
    include_count : int
        Number of `#include` directives in the document.
    define_count : int
        Number of `#define` directives in the document.
    script_count : int
        Number of `BeginScript` blocks in the document.
    diagnostics : tuple[IniDiagnosticInfo, ...]
        Validation diagnostics collected from `ConstructFile.validate()`.
    source_encoding : str
        Detected encoding name (e.g., ``"utf-8"``, ``"cp1252"``).
    formatted_text : str
        Formatted document text.
    raw_text : str
        Decoded raw text from the source bytes.
    tree_root : IniTreeItem
        Pure-Python mirror tree for collapsible outline preview.
    truncated : bool, default=False
        Whether the preview byte payload was truncated before parsing.
    """

    file_name: str
    schemas: tuple[str, ...]
    start_level: int
    block_count: int
    include_count: int
    define_count: int
    script_count: int
    diagnostics: tuple[IniDiagnosticInfo, ...]
    source_encoding: str
    formatted_text: str
    raw_text: str
    tree_root: IniTreeItem
    truncated: bool = False


def _diagnostic_to_info(diag: IniDiagnostic) -> IniDiagnosticInfo:
    """Convert a native `lotm.ini.IniDiagnostic` into `IniDiagnosticInfo`."""
    return IniDiagnosticInfo(
        message=diag.message,
        severity=str(diag.severity),
        line=diag.line,
        column=diag.column,
        code=diag.code,
    )


def _format_block_label(node: ConstructLevel) -> tuple[str, str]:
    """Build `(label, detail)` strings for a `ConstructLevel` tree item."""
    if node.property:
        prefix = f"{node.property} = {node.delimiter}"
    elif node.has_equals:
        prefix = f"{node.delimiter} ="
    else:
        prefix = node.delimiter or "<Block>"
    args_text = " ".join(node.args)
    label = f"{prefix} {args_text}".strip() if args_text else prefix
    return label, args_text


def _describe_ast_node(
    node: AstNode,
) -> tuple[IniNodeKind, str, str, str, str, bool, tuple[str, ...], int]:
    """Extract mirror-tree display fields from a native `lotm.ini` AST node."""
    if isinstance(node, ConstructLevel):
        label, detail = _format_block_label(node)
        return (
            IniNodeKind.BLOCK,
            label,
            detail,
            node.property,
            node.delimiter,
            node.has_equals,
            tuple(node.args),
            node.source_line,
        )
    if isinstance(node, StatementNode):
        if node.has_equals:
            label = f"{node.key} = {node.value}".strip()
            detail = node.value
        else:
            label = node.text
            detail = node.value
        return (
            IniNodeKind.STATEMENT,
            label,
            detail,
            "",
            "",
            node.has_equals,
            (),
            node.source_line,
        )
    if isinstance(node, IncludeNode):
        return (
            IniNodeKind.INCLUDE,
            f"#include {node.raw_path}".strip(),
            node.clean_path,
            "",
            "",
            False,
            (),
            node.source_line,
        )
    if isinstance(node, DefineNode):
        return (
            IniNodeKind.DEFINE,
            node.text,
            "",
            "",
            "",
            False,
            (),
            node.source_line,
        )
    if isinstance(node, ScriptNode):
        label = (
            f"{node.name} {node.identifier}".strip()
            if node.identifier
            else (node.name or "BeginScript")
        )
        return (
            IniNodeKind.SCRIPT,
            label,
            f"{len(node.content)} lines",
            "",
            "",
            False,
            (),
            node.source_line,
        )
    return (
        IniNodeKind.COMMENT,
        node.text.strip() or ";",
        "",
        "",
        "",
        False,
        (),
        node.source_line,
    )


def _create_tree_item(node: AstNode, *, parent: IniTreeItem) -> IniTreeItem:
    """Construct a mirror `IniTreeItem` (and recursive children) for `node`."""
    kind, label, detail, prop, delim, has_eq, args, line = _describe_ast_node(node)
    item = IniTreeItem(
        kind,
        label,
        detail=detail,
        property=prop,
        delimiter=delim,
        has_equals=has_eq,
        args=args,
        source_line=line,
        parent=parent,
    )
    if isinstance(node, ConstructLevel):
        for child in node:
            item.children.append(_create_tree_item(child, parent=item))
    return item


def _update_tree_item_from_node(item: IniTreeItem, node: AstNode) -> None:
    """Refresh an existing `IniTreeItem`'s display fields from `node`."""
    kind, label, detail, prop, delim, has_eq, args, line = _describe_ast_node(node)
    item.kind = kind
    item.label = label
    item.detail = detail
    item.property = prop
    item.delimiter = delim
    item.has_equals = has_eq
    item.args = args
    item.source_line = line


def _build_tree(doc: ConstructFile) -> IniTreeItem:
    """Build a complete pure-Python `IniTreeItem` hierarchy from `doc`."""
    root = IniTreeItem(IniNodeKind.BLOCK, doc.name or "Document")
    for node in doc:
        root.children.append(_create_tree_item(node, parent=root))
    return root


def _snapshot_from_ast(node: AstNode) -> IniNodeSnapshot:
    """Convert a native `lotm.ini` AST node and its subtree to an `IniNodeSnapshot`."""
    if isinstance(node, ConstructLevel):
        return IniNodeSnapshot(
            kind=IniNodeKind.BLOCK,
            property=node.property,
            delimiter=node.delimiter,
            has_equals=node.has_equals,
            args=tuple(node.args),
            expects_equals=node.expects_equals,
            expected_arity=str(node.expected_arity.name).lower(),
            comment=node.comment,
            header_comment=node.header_comment,
            end_token=node.end_token,
            end_comment=node.end_comment,
            source_line=node.source_line,
            source_end_line=node.source_end_line,
            children=tuple(_snapshot_from_ast(child) for child in node),
        )
    if isinstance(node, StatementNode):
        return IniNodeSnapshot(
            kind=IniNodeKind.STATEMENT,
            has_equals=node.has_equals,
            key=node.key,
            value=node.value,
            text=node.text,
            comment=node.comment,
            source_line=node.source_line,
        )
    if isinstance(node, IncludeNode):
        return IniNodeSnapshot(
            kind=IniNodeKind.INCLUDE,
            raw_path=node.raw_path,
            clean_path=node.clean_path,
            comment=node.comment,
            source_line=node.source_line,
        )
    if isinstance(node, DefineNode):
        return IniNodeSnapshot(
            kind=IniNodeKind.DEFINE,
            text=node.text,
            comment=node.comment,
            source_line=node.source_line,
        )
    if isinstance(node, ScriptNode):
        return IniNodeSnapshot(
            kind=IniNodeKind.SCRIPT,
            name=node.name,
            identifier=node.identifier,
            content=tuple(node.content),
            comment=node.comment,
            header_comment=node.header_comment,
            end_token=node.end_token,
            end_comment=node.end_comment,
            source_line=node.source_line,
            source_end_line=node.source_end_line,
        )
    return IniNodeSnapshot(
        kind=IniNodeKind.COMMENT,
        text=node.text,
        source_line=node.source_line,
        source_end_line=node.source_end_line,
    )


def _ast_from_snapshot(snapshot: IniNodeSnapshot) -> AstNode:
    """Materialize a native `lotm.ini` AST node subtree from `IniNodeSnapshot`."""
    if snapshot.kind == IniNodeKind.BLOCK:
        blk = ConstructLevel(
            delimiter=snapshot.delimiter,
            args=list(snapshot.args),
            property=snapshot.property,
            has_equals=snapshot.has_equals,
            comment=snapshot.comment,
            header_comment=snapshot.header_comment,
            end_token=snapshot.end_token or DEFAULT_END,
            end_comment=snapshot.end_comment,
            expects_equals=snapshot.expects_equals,
        )
        for child_snap in snapshot.children:
            blk.append(_ast_from_snapshot(child_snap))
        return blk
    if snapshot.kind == IniNodeKind.STATEMENT:
        if snapshot.text:
            text = snapshot.text
        elif snapshot.has_equals:
            text = f"{snapshot.key} = {snapshot.value}".strip()
        else:
            text = (
                f"{snapshot.key} {snapshot.value}".strip()
                if snapshot.value
                else snapshot.key
            )
        return StatementNode(text=text, comment=snapshot.comment)
    if snapshot.kind == IniNodeKind.INCLUDE:
        raw_path = snapshot.raw_path or f'"{snapshot.clean_path}"'
        return IncludeNode(raw_path=raw_path, comment=snapshot.comment)
    if snapshot.kind == IniNodeKind.DEFINE:
        return DefineNode(text=snapshot.text, comment=snapshot.comment)
    if snapshot.kind == IniNodeKind.SCRIPT:
        return ScriptNode(
            name=snapshot.name or "BeginScript",
            identifier=snapshot.identifier,
            comment=snapshot.comment,
            header_comment=snapshot.header_comment,
            end_token=snapshot.end_token or "EndScript",
            end_comment=snapshot.end_comment,
            content=list(snapshot.content),
        )
    return CommentNode(text=snapshot.text)


def _count_ast_nodes(doc: ConstructFile) -> tuple[int, int, int, int]:
    """Count `(blocks, includes, defines, scripts)` recursively in `doc`."""
    blocks = 0
    includes = 0
    defines = 0
    scripts = 0
    stack: list[AstNode] = list(doc)
    while stack:
        node = stack.pop()
        if isinstance(node, ConstructLevel):
            blocks += 1
            stack.extend(node)
        elif isinstance(node, IncludeNode):
            includes += 1
        elif isinstance(node, DefineNode):
            defines += 1
        elif isinstance(node, ScriptNode):
            scripts += 1
    return blocks, includes, defines, scripts


def build_ini_preview_snapshot(
    name: str,
    raw_bytes: bytes,
    *,
    truncated: bool = False,
    options: IniFormatOptionsSpec | None = None,
) -> IniPreviewSnapshot:
    """
    Build an `IniPreviewSnapshot` for preview widgets off the UI thread.

    Skips AST parsing when `truncated` is ``True`` so oversized previews render
    rapidly as raw decoded text without emitting partial-parse errors.

    Parameters
    ----------
    name : str
        Filename or virtual archive entry path.
    raw_bytes : bytes
        Entry bytes (full or prefix when `truncated` is ``True``).
    truncated : bool, default=False
        Whether `raw_bytes` was capped at the preview memory limit.
    options : IniFormatOptionsSpec | None, default=None
        Optional formatting specification used for formatted preview text.

    Returns
    -------
    IniPreviewSnapshot
        Immutable preview summary, text payloads, and mirror outline tree.
    """
    if truncated:
        encoding = "utf-8"
        if raw_bytes.startswith(b"\xef\xbb\xbf"):
            encoding = "utf-8-sig"
        elif raw_bytes.startswith(b"\xff\xfe"):
            encoding = "utf-16-le"
        elif raw_bytes.startswith(b"\xfe\xff"):
            encoding = "utf-16-be"
        raw_text = raw_bytes.decode(encoding, errors="replace").replace(
            "\x00", "\ufffd"
        )
        return IniPreviewSnapshot(
            file_name=name,
            schemas=(),
            start_level=0,
            block_count=0,
            include_count=0,
            define_count=0,
            script_count=0,
            diagnostics=(),
            source_encoding=encoding,
            formatted_text=raw_text,
            raw_text=raw_text,
            tree_root=IniTreeItem(IniNodeKind.BLOCK, name),
            truncated=True,
        )

    session = IniDocumentSession.from_bytes(name, raw_bytes)
    raw_text = raw_bytes.decode(session.source_encoding, errors="replace").replace(
        "\x00",
        "\ufffd",
    )
    formatted_text = session.render(options)
    blocks, includes, defines, scripts = _count_ast_nodes(session._doc)
    schemas = tuple(group.name for group in session.delimiters if group.name)
    return IniPreviewSnapshot(
        file_name=name,
        schemas=schemas,
        start_level=session.start_level,
        block_count=blocks,
        include_count=includes,
        define_count=defines,
        script_count=scripts,
        diagnostics=session.diagnostics(),
        source_encoding=session.source_encoding,
        formatted_text=formatted_text,
        raw_text=raw_text,
        tree_root=session.tree_root,
        truncated=False,
    )


class IniDocumentSession:
    """
    Pure-Python session facade wrapping `lotm.ini.ConstructFile` with mirror-tree
    synchronization, encoding/line-ending preservation, and `StableVector` reloads.

    Notes
    -----
    Because `lotm.ini.ConstructFile` handles are lock-free C++ ASTs, use this
    session strictly on a single owning thread (or pass immutable bytes/snapshots
    across `JobManager` worker boundaries).
    """

    def __init__(
        self,
        name: str,
        doc: ConstructFile,
        *,
        original_bytes: bytes,
        line_ending: LineEnding,
    ) -> None:
        self._name = name
        self._doc = doc
        self._original_bytes = original_bytes
        self._line_ending: LineEnding = line_ending
        self._tree_root = _build_tree(doc)

    @classmethod
    def from_disk(
        cls,
        file_path: str | os.PathLike[str],
        *,
        strict: bool = False,
    ) -> IniDocumentSession:
        """
        Open and parse a `.ini` or `.inc` file from disk.

        Opens `file_path` once and enforces `MAX_INI_FILE_SIZE` via `os.fstat`
        before reading payload bytes into RAM.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to an existing `.ini` or `.inc` file.
        strict : bool, default=False
            Whether to raise `IniParseForgeError` on structural parse errors.

        Returns
        -------
        IniDocumentSession
            Initialized INI/INC document session.

        Raises
        ------
        IniIOError
            If the file does not exist or cannot be read.
        IniSecurityForgeError
            If the file exceeds `MAX_INI_FILE_SIZE` or security bounds.
        IniParseForgeError
            If `file_path` extension is invalid or `strict=True` fails parsing.
        """
        path = Path(file_path)
        raw_bytes = read_bounded_disk_bytes(
            path,
            MAX_INI_FILE_SIZE,
            kind_label="INI/INC",
            security_error_cls=IniSecurityForgeError,
            io_error_cls=IniIOError,
            translate_os_error=raise_translated_ini_error,
        )
        return cls.from_bytes(
            path.name,
            raw_bytes,
            original_bytes=raw_bytes,
            strict=strict,
        )

    @classmethod
    def from_bytes(
        cls,
        name: str,
        raw_bytes: bytes,
        *,
        original_bytes: bytes | None = None,
        strict: bool = False,
    ) -> IniDocumentSession:
        """
        Parse raw `.ini` or `.inc` bytes into an `IniDocumentSession`.

        Parameters
        ----------
        name : str
            Filename or virtual path (its extension determines `.ini`/`.inc`).
        raw_bytes : bytes
            Current document bytes to parse.
        original_bytes : bytes | None, default=None
            Optional unmodified source bytes retained for revert/diffing (e.g.,
            when opening an already-staged archive entry).
        strict : bool, default=False
            Whether to raise `IniParseForgeError` on structural parse errors.

        Returns
        -------
        IniDocumentSession
            Initialized INI/INC document session.
        """
        if len(raw_bytes) > MAX_INI_FILE_SIZE:
            raise IniSecurityForgeError(
                f"Document '{name}' ({len(raw_bytes):,} bytes) exceeds maximum "
                f"allowed INI/INC size ({MAX_INI_FILE_SIZE:,} bytes).",
                name,
            )
        try:
            doc = parse_ini(name, strict=strict, file_content=raw_bytes)
        except Exception as exc:
            raise_translated_ini_error(exc, f"parse '{name}'")

        line_ending = normalize_line_ending(doc.source_line_ending)
        baseline = original_bytes if original_bytes is not None else bytes(raw_bytes)
        return cls(
            name,
            doc,
            original_bytes=baseline,
            line_ending=line_ending,
        )

    @property
    def name(self) -> str:
        """Document filename or virtual path."""
        return self._name

    @property
    def source_encoding(self) -> str:
        """Detected source character encoding (e.g., ``"utf-8"``, ``"cp1252"``)."""
        return self._doc.source_encoding or "utf-8"

    @property
    def line_ending(self) -> LineEnding:
        """Detected line ending style (``"\\r\\n"`` or ``"\\n"``)."""
        return self._line_ending

    @property
    def has_bom(self) -> bool:
        """Whether the parsed source bytes carried a Unicode BOM prefix."""
        return bool(self._doc.has_bom)

    @property
    def start_level(self) -> int:
        """Detected starting logical nesting depth (non-zero for ``.inc`` files)."""
        return self._doc.start_level

    @property
    def delimiters(self) -> tuple[DelimiterGroup, ...]:
        """Schema `DelimiterGroup` instances detected on the document."""
        return tuple(self._doc.delimiters)

    @property
    def active_group(self) -> int | None:
        """Index of the active `DelimiterGroup` in `delimiters`, or ``None``."""
        return self._doc.active_group

    @property
    def original_bytes(self) -> bytes:
        """Unmodified baseline bytes retained for revert and no-op detection."""
        return self._original_bytes

    @property
    def tree_root(self) -> IniTreeItem:
        """Root node of the synchronized pure-Python mirror tree."""
        return self._tree_root

    def _resolve_ast_container(
        self,
        path: NodePath,
    ) -> tuple[ConstructFile | ConstructLevel, IniTreeItem]:
        """Resolve a container node (`ConstructFile` or `ConstructLevel`) by path."""
        current_ast: ConstructFile | ConstructLevel = self._doc
        current_item = self._tree_root
        for index in path:
            if index < 0 or index >= len(current_ast):
                raise IniValidationError(
                    f"Node path {path} is out of bounds.",
                )
            child = current_ast[index]
            if not isinstance(child, ConstructLevel):
                raise IniValidationError(
                    f"Node at path {path} is not a container block.",
                )
            current_ast = child
            current_item = current_item.children[index]
        return current_ast, current_item

    def _resolve_ast_node(
        self,
        path: NodePath,
    ) -> tuple[ConstructFile | ConstructLevel, int, AstNode, IniTreeItem]:
        """Resolve `(parent_ast, index, node_ast, mirror_item)` for `path`."""
        if not path:
            raise IniValidationError("NodePath cannot be empty for node access.")
        parent_ast, parent_item = self._resolve_ast_container(path[:-1])
        index = path[-1]
        if index < 0 or index >= len(parent_ast):
            raise IniValidationError(
                f"Node path {path} is out of bounds.",
            )
        return parent_ast, index, parent_ast[index], parent_item.children[index]

    def diagnostics(self) -> tuple[IniDiagnosticInfo, ...]:
        """
        Run `ConstructFile.validate()` and return immutable diagnostics.

        Returns
        -------
        tuple[IniDiagnosticInfo, ...]
            Ordered validation errors and style warnings.

        Raises
        ------
        IniError
            If native AST validation fails unexpectedly.
        """
        try:
            native_diags = self._doc.validate()
        except Exception as exc:
            raise_translated_ini_error(exc, f"validate '{self._name}'")
        return tuple(_diagnostic_to_info(item) for item in native_diags)

    def render(self, options: IniFormatOptionsSpec | None = None) -> str:
        """
        Serialize the current AST to text using optional `IniFormatOptionsSpec`.

        Parameters
        ----------
        options : IniFormatOptionsSpec | None, default=None
            Optional formatting rules; defaults to lossless roundtrip output.

        Returns
        -------
        str
            Serialized INI/INC source text.

        Raises
        ------
        IniError
            If AST serialization fails.
        """
        lotm_opts = options.to_lotm() if options is not None else None
        try:
            return self._doc.print(lotm_opts)
        except Exception as exc:
            raise_translated_ini_error(exc, f"render '{self._name}'")

    def serialize_bytes(
        self,
        options: IniFormatOptionsSpec | None = None,
        *,
        encoding: str | None = None,
        line_ending: LineEnding | None = None,
    ) -> tuple[bytes, str | None]:
        """
        Render and encode the current AST via native `ConstructFile.to_bytes()`.

        Parameters
        ----------
        options : IniFormatOptionsSpec | None, default=None
            Optional formatting rules applied during rendering.
        encoding : str | None, default=None
            Target encoding override; defaults to `source_encoding`.
        line_ending : LineEnding | None, default=None
            Target line ending override; defaults to `self.line_ending`.

        Returns
        -------
        tuple[bytes, str | None]
            ``(encoded_bytes, warning_message)`` where `warning_message` is
            non-``None`` if a legacy codec (such as ``cp1252``) could not encode
            all characters and fell back to UTF-8.

        Raises
        ------
        IniValidationError
            If `encoding` is not a supported text codec.
        """
        lotm_opts = options.to_lotm() if options is not None else None
        target_enc = encoding if encoding is not None else self.source_encoding
        target_ending = line_ending if line_ending is not None else self._line_ending
        try:
            result = self._doc.to_bytes(
                lotm_opts,
                encoding=target_enc,
                line_ending=target_ending,
                strict_encoding=False,
            )
        except Exception as exc:
            raise_translated_ini_error(exc, f"serialize '{self._name}'")
        return result.data, result.warning

    def repair(self, unsafe: bool = False) -> tuple[IniDiagnosticInfo, ...]:
        """
        Apply `ConstructFile.repair(unsafe=unsafe)` and rebuild the mirror tree.

        Parameters
        ----------
        unsafe : bool, default=False
            If ``True``, allows potentially lossy structural repairs in addition
            to safe automatic fixes.

        Returns
        -------
        tuple[IniDiagnosticInfo, ...]
            Diagnostics describing repairs applied by `lotm.ini`.
        """
        try:
            repairs = self._doc.repair(unsafe=unsafe)
        except Exception as exc:
            raise_translated_ini_error(exc, f"repair '{self._name}'")
        self._tree_root = _build_tree(self._doc)
        return tuple(_diagnostic_to_info(item) for item in repairs)

    def preview_repair(
        self,
        unsafe: bool = False,
    ) -> tuple[bytes, bytes, tuple[IniDiagnosticInfo, ...]]:
        """
        Evaluate `ConstructFile.repair(unsafe=unsafe)` on a cloned AST safely.

        Avoids mutating the live `ConstructFile` or mirror tree while computing
        `(before_bytes, after_bytes, repairs)` for `RepairDocumentCommand`.

        Parameters
        ----------
        unsafe : bool, default=False
            If ``True``, enables potentially lossy structural repairs.

        Returns
        -------
        tuple[bytes, bytes, tuple[IniDiagnosticInfo, ...]]
            Pair of pre/post serialized bytes and applied repair diagnostics.
        """
        before_bytes, _warn = self.serialize_bytes()
        try:
            cloned_doc = self._doc.clone()
            repairs = cloned_doc.repair(unsafe=unsafe)
        except Exception as exc:
            raise_translated_ini_error(exc, f"repair '{self._name}'")
        cloned_session = IniDocumentSession(
            self._name,
            cloned_doc,
            original_bytes=self._original_bytes,
            line_ending=self._line_ending,
        )
        after_bytes, _warn_after = cloned_session.serialize_bytes()
        return (
            before_bytes,
            after_bytes,
            tuple(_diagnostic_to_info(item) for item in repairs),
        )

    def reclaim_retired(self, *, new_original_bytes: bytes | None = None) -> None:
        """
        Reclaim retired `StableVector` slots via C++ `.clone()` without re-parsing.

        Parameters
        ----------
        new_original_bytes : bytes | None, default=None
            Optional baseline bytes to retain (e.g., after a disk save).

        Raises
        ------
        IniError
            If native AST cloning fails unexpectedly.
        """
        try:
            cloned_doc = self._doc.clone()
        except Exception as exc:
            raise_translated_ini_error(exc, f"compact '{self._name}'")
        self._doc = cloned_doc
        if new_original_bytes is not None:
            self._original_bytes = bytes(new_original_bytes)
            self._line_ending = detect_baseline_line_ending(
                new_original_bytes,
                cloned_doc.source_encoding or "utf-8",
            )

    def clear(self) -> None:
        """Release all child AST nodes owned by this session on teardown."""
        self._doc.clear()
        self._tree_root = IniTreeItem(IniNodeKind.BLOCK, self._name)

    def reload_from_bytes(
        self,
        raw_bytes: bytes,
        *,
        update_original: bool = False,
    ) -> None:
        """
        Re-parse `raw_bytes` into a fresh `ConstructFile` to reclaim retired
        `StableVector` nodes and rebuild the mirror tree.

        Parameters
        ----------
        raw_bytes : bytes
            Serialized document bytes to re-parse.
        update_original : bool, default=False
            When ``True`` (e.g., after saving), updates `original_bytes` and
            `line_ending` to match `raw_bytes`.

        Raises
        ------
        IniSecurityForgeError
            If `raw_bytes` exceeds `MAX_INI_FILE_SIZE`.
        IniError
            If re-parsing fails.
        """
        if len(raw_bytes) > MAX_INI_FILE_SIZE:
            raise IniSecurityForgeError(
                f"Document '{self._name}' ({len(raw_bytes):,} bytes) exceeds maximum "
                f"allowed INI/INC size ({MAX_INI_FILE_SIZE:,} bytes).",
                self._name,
            )
        try:
            fresh_doc = parse_ini(self._name, strict=False, file_content=raw_bytes)
        except Exception as exc:
            raise_translated_ini_error(exc, f"reload '{self._name}'")
        self._doc = fresh_doc
        if update_original:
            self._original_bytes = bytes(raw_bytes)
            self._line_ending = normalize_line_ending(fresh_doc.source_line_ending)
        self._tree_root = _build_tree(fresh_doc)

    def snapshot_at(self, path: NodePath) -> IniNodeSnapshot:
        """
        Capture an immutable `IniNodeSnapshot` of the node at `path`.

        Parameters
        ----------
        path : NodePath
            Index path locating the target AST node.

        Returns
        -------
        IniNodeSnapshot
            Immutable snapshot including recursive child snapshots for blocks.

        Raises
        ------
        IniValidationError
            If `path` is empty or out of bounds.
        """
        _parent, _idx, node, _item = self._resolve_ast_node(path)
        return _snapshot_from_ast(node)

    def edit_block_header(
        self,
        path: NodePath,
        *,
        property: str,
        delimiter: str,
        has_equals: bool,
        args: Sequence[str],
        comment: str = "",
        header_comment: str = "",
        end_token: str = DEFAULT_END,
        end_comment: str = "",
    ) -> None:
        """
        Update header fields atomically on the `ConstructLevel` block at `path`.

        Parameters
        ----------
        path : NodePath
            Index path locating the target `ConstructLevel` block.
        property : str
            Structured-value left-hand key (empty for standard blocks).
        delimiter : str
            Block delimiter keyword.
        has_equals : bool
            Whether the header includes ``=``.
        args : Sequence[str]
            Ordered block header arguments.
        comment : str, default=""
            Preceding comment lines.
        header_comment : str, default=""
            Inline comment on the opening header line.
        end_token : str, default=DEFAULT_END
            Closing keyword token.
        end_comment : str, default=""
            Inline comment on the closing keyword line.

        Raises
        ------
        IniValidationError
            If `path` does not point to a `ConstructLevel` block.
        IniSecurityForgeError
            If any header field exceeds legacy 32-bit SAGE buffer limits.
        """
        _parent, _idx, node, item = self._resolve_ast_node(path)
        if not isinstance(node, ConstructLevel):
            raise IniValidationError(
                f"Node at path {path} is not a ConstructLevel block.",
            )
        prior = (
            node.property,
            node.delimiter,
            node.has_equals,
            list(node.args),
            node.comment,
            node.header_comment,
            node.end_token,
            node.end_comment,
        )
        try:
            node.property = property
            node.delimiter = delimiter
            node.has_equals = has_equals
            node.args = list(args)
            node.comment = comment
            node.header_comment = header_comment
            node.end_token = end_token or DEFAULT_END
            node.end_comment = end_comment
        except Exception as exc:
            with contextlib.suppress(Exception):
                (
                    node.property,
                    node.delimiter,
                    node.has_equals,
                    node.args,
                    node.comment,
                    node.header_comment,
                    node.end_token,
                    node.end_comment,
                ) = prior
            raise_translated_ini_error(exc, f"edit block header in '{self._name}'")
        _update_tree_item_from_node(item, node)

    def edit_statement(
        self,
        path: NodePath,
        *,
        key: str,
        value: str = "",
        has_equals: bool = True,
        comment: str = "",
    ) -> None:
        """
        Update key, value, equals sign, and comment on a `StatementNode`.

        Parameters
        ----------
        path : NodePath
            Index path locating the target `StatementNode`.
        key : str
            Left-hand property name or flag token (must be non-empty).
        value : str, default=""
            Right-hand value text.
        has_equals : bool, default=True
            Whether to format the statement with ``=``.
        comment : str, default=""
            Optional inline comment.

        Raises
        ------
        IniValidationError
            If `path` is not a `StatementNode` or `key` is empty.
        """
        _parent, _idx, node, item = self._resolve_ast_node(path)
        if not isinstance(node, StatementNode):
            raise IniValidationError(
                f"Node at path {path} is not a StatementNode.",
            )
        clean_key = key.strip()
        clean_val = value.strip()
        if not clean_key:
            raise IniValidationError("Statement key cannot be empty.")
        text = (
            f"{clean_key} = {clean_val}"
            if has_equals
            else (f"{clean_key} {clean_val}".strip() if clean_val else clean_key)
        )
        prior_text = node.text
        prior_comment = node.comment
        try:
            node.text = text
            node.comment = comment
        except Exception as exc:
            with contextlib.suppress(Exception):
                node.text = prior_text
                node.comment = prior_comment
            raise_translated_ini_error(exc, f"edit statement in '{self._name}'")
        _update_tree_item_from_node(item, node)

    def edit_leaf(self, path: NodePath, snapshot: IniNodeSnapshot) -> None:
        """
        Update a non-block AST node atomically from `snapshot`.

        Parameters
        ----------
        path : NodePath
            Index path locating the target leaf or script node.
        snapshot : IniNodeSnapshot
            Replacement field values matching the target node's kind.

        Raises
        ------
        IniValidationError
            If the node at `path` does not match `snapshot.kind`.
        IniSecurityForgeError
            If updated values exceed legacy 32-bit SAGE buffer bounds.
        """
        _parent, _idx, node, item = self._resolve_ast_node(path)
        if isinstance(node, IncludeNode) and snapshot.kind == IniNodeKind.INCLUDE:
            prior_inc = (node.raw_path, node.comment)
            try:
                node.raw_path = snapshot.raw_path or f'"{snapshot.clean_path}"'
                node.comment = snapshot.comment
            except Exception as exc:
                with contextlib.suppress(Exception):
                    node.raw_path, node.comment = prior_inc
                raise_translated_ini_error(exc, f"edit node in '{self._name}'")
        elif isinstance(node, DefineNode) and snapshot.kind == IniNodeKind.DEFINE:
            prior_def = (node.text, node.comment)
            try:
                node.text = snapshot.text
                node.comment = snapshot.comment
            except Exception as exc:
                with contextlib.suppress(Exception):
                    node.text, node.comment = prior_def
                raise_translated_ini_error(exc, f"edit node in '{self._name}'")
        elif isinstance(node, ScriptNode) and snapshot.kind == IniNodeKind.SCRIPT:
            prior_scr = (
                node.name,
                node.identifier,
                node.comment,
                node.header_comment,
                node.end_token,
                node.end_comment,
                list(node.content),
            )
            try:
                node.name = snapshot.name or "BeginScript"
                node.identifier = snapshot.identifier
                node.comment = snapshot.comment
                node.header_comment = snapshot.header_comment
                node.end_token = snapshot.end_token or "EndScript"
                node.end_comment = snapshot.end_comment
                node.content = list(snapshot.content)
            except Exception as exc:
                with contextlib.suppress(Exception):
                    (
                        node.name,
                        node.identifier,
                        node.comment,
                        node.header_comment,
                        node.end_token,
                        node.end_comment,
                        node.content,
                    ) = prior_scr
                raise_translated_ini_error(exc, f"edit node in '{self._name}'")
        elif isinstance(node, CommentNode) and snapshot.kind == IniNodeKind.COMMENT:
            prior_text = node.text
            try:
                node.text = snapshot.text
            except Exception as exc:
                with contextlib.suppress(Exception):
                    node.text = prior_text
                raise_translated_ini_error(exc, f"edit node in '{self._name}'")
        elif isinstance(node, StatementNode) and snapshot.kind == IniNodeKind.STATEMENT:
            prior_stmt = (node.text, node.comment)
            try:
                if snapshot.text:
                    node.text = snapshot.text
                else:
                    node.text = (
                        f"{snapshot.key} = {snapshot.value}".strip()
                        if snapshot.has_equals
                        else f"{snapshot.key} {snapshot.value}".strip()
                    )
                node.comment = snapshot.comment
            except Exception as exc:
                with contextlib.suppress(Exception):
                    node.text, node.comment = prior_stmt
                raise_translated_ini_error(exc, f"edit node in '{self._name}'")
        else:
            raise IniValidationError(
                f"Node kind '{type(node).__name__}' does not match snapshot "
                f"kind '{snapshot.kind}'.",
            )
        _update_tree_item_from_node(item, node)

    def insert_node(
        self,
        parent_path: NodePath,
        row: int,
        snapshot: IniNodeSnapshot,
    ) -> NodePath:
        """
        Construct a node from `snapshot` and insert it at `(parent_path, row)`.

        Parameters
        ----------
        parent_path : NodePath
            Index path of the destination container (`()` for root).
        row : int
            Zero-based insertion index inside `parent_path`.
        snapshot : IniNodeSnapshot
            Immutable node (and subtree) specification to materialize.

        Returns
        -------
        NodePath
            Index path of the newly inserted node.

        Raises
        ------
        IniValidationError
            If `parent_path` is invalid or `row` is out of bounds.
        """
        parent_ast, parent_item = self._resolve_ast_container(parent_path)
        if row < 0 or row > len(parent_ast):
            raise IniValidationError(
                f"Insert row {row} is out of bounds for parent {parent_path}.",
            )
        try:
            node = _ast_from_snapshot(snapshot)
            parent_ast.insert(row, node)
        except Exception as exc:
            raise_translated_ini_error(exc, f"insert node into '{self._name}'")
        item = _create_tree_item(node, parent=parent_item)
        parent_item.children.insert(row, item)
        return (*parent_path, row)

    def remove_node(self, path: NodePath) -> IniNodeSnapshot:
        """
        Remove the node at `path` and return its captured `IniNodeSnapshot`.

        Parameters
        ----------
        path : NodePath
            Index path of the node to remove.

        Returns
        -------
        IniNodeSnapshot
            Immutable snapshot enabling undo re-insertion.

        Raises
        ------
        IniValidationError
            If `path` is empty or out of bounds.
        """
        parent_ast, index, node, _item = self._resolve_ast_node(path)
        snapshot = _snapshot_from_ast(node)
        try:
            parent_ast.pop(index)
        except Exception as exc:
            raise_translated_ini_error(exc, f"remove node from '{self._name}'")
        parent_item = self._resolve_ast_container(path[:-1])[1]
        del parent_item.children[index]
        return snapshot

    def validate_move(
        self,
        source_path: NodePath,
        target_parent_path: NodePath,
        target_row: int,
    ) -> str | None:
        """
        Validate moving a node via native `ConstructFile.validate_move()`.

        Parameters
        ----------
        source_path : NodePath
            Non-empty `NodePath` of the node being moved.
        target_parent_path : NodePath
            `NodePath` of the destination container (``()`` for document root).
        target_row : int
            Pre-removal insertion index inside `target_parent_path`.

        Returns
        -------
        str | None
            Human-readable rejection reason if invalid, or ``None`` if valid.
        """
        if not source_path:
            return "Cannot move the document root."
        try:
            _src_parent, _src_idx, source_node, _src_item = self._resolve_ast_node(
                source_path,
            )
        except IniValidationError:
            return "Source node does not exist."

        try:
            target_parent_ast, _target_parent_item = self._resolve_ast_container(
                target_parent_path,
            )
        except IniValidationError:
            return "Target parent container does not exist or is not a block."

        if target_row < 0 or target_row > len(target_parent_ast):
            return "Target insertion row is out of bounds."

        source_parent_path = source_path[:-1]
        source_row = source_path[-1]
        if target_parent_path == source_parent_path and target_row in (
            source_row,
            source_row + 1,
        ):
            return "Item is already at the target position."

        if target_parent_path == ():
            native_parent: ConstructLevel | None = None
        else:
            assert isinstance(target_parent_ast, ConstructLevel)
            native_parent = target_parent_ast
        try:
            return self._doc.validate_move(source_node, native_parent, target_row)
        except Exception as exc:
            raise_translated_ini_error(exc, f"validate move in '{self._name}'")

    def move_node(
        self,
        source_path: NodePath,
        target_parent_path: NodePath,
        target_row: int,
    ) -> NodePath:
        """
        Move a node from `source_path` to `(target_parent_path, target_row)`.

        Parameters
        ----------
        source_path : NodePath
            Path of the node to move.
        target_parent_path : NodePath
            Path of the destination container (`()` for document root).
        target_row : int
            Pre-removal insertion index in `target_parent_path`.

        Returns
        -------
        NodePath
            Final post-move `NodePath` of the moved node.
        """
        source_parent_ast, source_row, source_node, source_item = (
            self._resolve_ast_node(source_path)
        )
        target_parent_ast, target_parent_item = self._resolve_ast_container(
            target_parent_path,
        )
        if target_row < 0 or target_row > len(target_parent_ast):
            raise IniValidationError(
                f"Move target row {target_row} is out of bounds.",
            )
        if (
            len(target_parent_path) >= len(source_path)
            and target_parent_path[: len(source_path)] == source_path
        ):
            raise IniValidationError(
                "Cannot move a block into itself or one of its descendants.",
            )

        source_parent_path = source_path[:-1]
        same_parent = source_parent_path == target_parent_path
        final_row = (
            target_row - 1 if (same_parent and target_row > source_row) else target_row
        )
        if same_parent and final_row == source_row:
            return source_path

        try:
            if same_parent:
                source_parent_ast.move(source_row, final_row)
            else:
                self._doc.move_to(source_node, target_parent_ast, final_row)
        except Exception as exc:
            raise_translated_ini_error(exc, f"move node in '{self._name}'")

        if same_parent:
            moved_item = source_item
            del target_parent_item.children[source_row]
            target_parent_item.children.insert(final_row, moved_item)
        else:
            src_parent_item = self._resolve_ast_container(source_parent_path)[1]
            del src_parent_item.children[source_row]
            source_item.parent = target_parent_item
            target_parent_item.children.insert(final_row, source_item)

        return source_item.node_path()


__all__ = [
    "MAX_INI_FILE_SIZE",
    "FormatPreset",
    "IniDiagnosticInfo",
    "IniDocumentSession",
    "IniFormatOptionsSpec",
    "IniNodeKind",
    "IniNodeSnapshot",
    "IniPreviewSnapshot",
    "IniTreeItem",
    "build_ini_preview_snapshot",
]
