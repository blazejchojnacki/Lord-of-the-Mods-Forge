"""
@file src/lotm_forge/core/str_document.py
@brief Pure-Python SAGE `.str` localization session wrapping lotm.strings.StrDocument.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from lotm.strings import (
    DEFAULT_END,
    MAX_STR_FILE_SIZE,
    StrDiagnostic,
    StrDocument,
    StrEntry,
    parse_str,
)

from .errors import (
    StrIOError,
    StrSecurityForgeError,
    StrValidationError,
    raise_translated_str_error,
)
from .format_options import (
    LineEnding,
    StrFormatOptionsSpec,
    detect_baseline_line_ending,
    normalize_line_ending,
)
from .paths import read_bounded_disk_bytes


@dataclass(frozen=True, slots=True)
class StrDiagnosticInfo:
    """
    Immutable diagnostic snapshot converted from `lotm.strings.StrDiagnostic`.

    Attributes
    ----------
    message : str
        Human-readable diagnostic description.
    severity : str
        Severity level (``"error"`` or ``"warning"``).
    line : int
        1-based source line number (``0`` for synthetic entries).
    column : int
        1-based source column number.
    code : str
        Machine-readable diagnostic code (e.g., ``"duplicate-key"``).
    """

    message: str
    severity: str
    line: int
    column: int
    code: str


@dataclass(frozen=True, slots=True)
class StrEntrySnapshot:
    """
    Immutable snapshot of a single localization entry in a `.str` file.

    Attributes
    ----------
    category : str
        Localization category prefix before ``:`` (e.g., ``"OBJECT"``, ``"GUI"``).
    identifier : str
        Entry identifier suffix after ``:`` (e.g., ``"GondorSoldier"``).
    text : str
        Unquoted localized string value (preserving ``\\n`` escape sequences).
    comment : str, default=""
        Preceding comment lines attached to the entry.
    header_comment : str, default=""
        Inline comment on the ``Category:Identifier`` header line.
    end_token : str, default="End"
        Closing keyword token for the entry.
    end_comment : str, default=""
        Inline comment on the closing keyword line.
    source_line : int, default=0
        1-based opening line number from the last parse.
    source_end_line : int, default=0
        1-based closing line number from the last parse.
    """

    category: str
    identifier: str
    text: str
    comment: str = ""
    header_comment: str = ""
    end_token: str = DEFAULT_END
    end_comment: str = ""
    source_line: int = 0
    source_end_line: int = 0

    @property
    def full_key(self) -> str:
        """Combined ``CATEGORY:Identifier`` key string."""
        return f"{self.category}:{self.identifier}"


@dataclass(frozen=True, slots=True)
class StrPreviewSnapshot:
    """
    Immutable parsed summary and entry payloads for `StrPreviewWidget`.

    Attributes
    ----------
    file_name : str
        Filename or virtual archive entry path.
    entry_count : int
        Number of `StrEntry` blocks in the document.
    total_top_level_items : int
        Total top-level AST nodes including standalone comments/statements.
    category_counts : tuple[tuple[str, int], ...]
        Sorted ``(category, count)`` summary pairs.
    duplicate_keys : tuple[str, ...]
        Case-insensitive duplicate ``Category:Identifier`` keys.
    errors : tuple[str, ...]
        Lenient parser diagnostics recorded on `StrDocument.errors`.
    source_encoding : str
        Detected character encoding name.
    formatted_text : str
        Formatted `.str` text payload.
    raw_text : str
        Decoded raw `.str` text payload.
    entries : tuple[StrEntrySnapshot, ...]
        Snapshot records for each `StrEntry` row.
    truncated : bool, default=False
        Whether the preview byte payload was truncated before parsing.
    diagnostics : tuple[StrDiagnosticInfo, ...], default=()
        Structured AST validation diagnostics from `StrDocument.validate()`.
    """

    file_name: str
    entry_count: int
    total_top_level_items: int
    category_counts: tuple[tuple[str, int], ...]
    duplicate_keys: tuple[str, ...]
    errors: tuple[str, ...]
    source_encoding: str
    formatted_text: str
    raw_text: str
    entries: tuple[StrEntrySnapshot, ...]
    truncated: bool = False
    diagnostics: tuple[StrDiagnosticInfo, ...] = ()


def _str_diagnostic_to_info(diag: StrDiagnostic) -> StrDiagnosticInfo:
    """Convert a native `lotm.strings.StrDiagnostic` into `StrDiagnosticInfo`."""
    return StrDiagnosticInfo(
        message=diag.message,
        severity=str(diag.severity),
        line=diag.line,
        column=diag.column,
        code=diag.code,
    )


def _entry_to_snapshot(entry: StrEntry) -> StrEntrySnapshot:
    """Convert a native `lotm.strings.StrEntry` into a `StrEntrySnapshot`."""
    return StrEntrySnapshot(
        category=entry.category,
        identifier=entry.identifier,
        text=entry.get_text("") or "",
        comment=entry.comment,
        header_comment=entry.header_comment,
        end_token=entry.end_token or DEFAULT_END,
        end_comment=entry.end_comment,
        source_line=entry.source_line,
        source_end_line=entry.source_end_line,
    )


def _snapshot_to_entry(snapshot: StrEntrySnapshot) -> StrEntry:
    """Construct a native `lotm.strings.StrEntry` from `StrEntrySnapshot`."""
    entry = StrEntry(
        snapshot.category,
        snapshot.identifier,
        comment=snapshot.comment,
        header_comment=snapshot.header_comment,
        end_token=snapshot.end_token or DEFAULT_END,
        end_comment=snapshot.end_comment,
    )
    entry.set_text(snapshot.text)
    return entry


def build_str_preview_snapshot(
    name: str,
    raw_bytes: bytes,
    *,
    truncated: bool = False,
    options: StrFormatOptionsSpec | None = None,
) -> StrPreviewSnapshot:
    """
    Build a `StrPreviewSnapshot` for `.str` preview widgets off the UI thread.

    Skips AST parsing when `truncated` is ``True`` so oversized previews render
    as syntax-highlighted raw text with a truncation banner.

    Parameters
    ----------
    name : str
        Filename or virtual archive entry path.
    raw_bytes : bytes
        Raw `.str` payload bytes (or capped prefix if `truncated` is ``True``).
    truncated : bool, default=False
        Whether `raw_bytes` was truncated at the preview byte limit.
    options : StrFormatOptionsSpec | None, default=None
        Optional formatting specification used to render `formatted_text`.

    Returns
    -------
    StrPreviewSnapshot
        Immutable parsed summary and text payloads.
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
        return StrPreviewSnapshot(
            file_name=name,
            entry_count=0,
            total_top_level_items=0,
            category_counts=(),
            duplicate_keys=(),
            errors=(),
            source_encoding=encoding,
            formatted_text=raw_text,
            raw_text=raw_text,
            entries=(),
            truncated=True,
        )

    session = StrDocumentSession.from_bytes(name, raw_bytes)
    raw_text = raw_bytes.decode(session.source_encoding, errors="replace").replace(
        "\x00",
        "\ufffd",
    )
    entries = session.entries
    counts = Counter(entry.category for entry in entries)
    return StrPreviewSnapshot(
        file_name=name,
        entry_count=len(entries),
        total_top_level_items=len(session._doc),
        category_counts=tuple(sorted(counts.items())),
        duplicate_keys=session.duplicate_keys(),
        errors=session.errors,
        source_encoding=session.source_encoding,
        formatted_text=session.render(options),
        raw_text=raw_text,
        entries=entries,
        truncated=False,
        diagnostics=session.diagnostics(),
    )


class StrDocumentSession:
    """
    Pure-Python session facade wrapping `lotm.strings.StrDocument`.

    Maintains a row mapping over `StrEntry` elements so edits, inserts,
    removals, and reorders preserve top-level standalone comments and orphaned
    statements losslessly.
    """

    def __init__(
        self,
        name: str,
        doc: StrDocument,
        *,
        original_bytes: bytes,
        line_ending: LineEnding,
    ) -> None:
        self._name = name
        self._doc = doc
        self._original_bytes = original_bytes
        self._line_ending: LineEnding = line_ending
        self._entry_indices: list[int] = []
        self._rebuild_index()

    @classmethod
    def from_disk(
        cls,
        file_path: str | os.PathLike[str],
        *,
        strict: bool = False,
    ) -> StrDocumentSession:
        """
        Open and parse a `.str` localization file from disk.

        Opens `file_path` once and enforces `MAX_STR_FILE_SIZE` via `os.fstat`
        before reading payload bytes into RAM.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to an existing `.str` localization file.
        strict : bool, default=False
            Whether to raise `StrParseForgeError` on structural parse errors.

        Returns
        -------
        StrDocumentSession
            Initialized localization document session.

        Raises
        ------
        StrIOError
            If the file does not exist or cannot be read.
        StrSecurityForgeError
            If the file exceeds `MAX_STR_FILE_SIZE` or SAGE buffer limits.
        StrParseForgeError
            If the extension is invalid or `strict=True` fails parsing.
        """
        path = Path(file_path)
        raw_bytes = read_bounded_disk_bytes(
            path,
            MAX_STR_FILE_SIZE,
            kind_label="STR",
            security_error_cls=StrSecurityForgeError,
            io_error_cls=StrIOError,
            translate_os_error=raise_translated_str_error,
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
    ) -> StrDocumentSession:
        """
        Parse raw `.str` bytes into a `StrDocumentSession`.

        Parameters
        ----------
        name : str
            Filename or virtual path (must end with ``.str``).
        raw_bytes : bytes
            Current `.str` bytes to parse.
        original_bytes : bytes | None, default=None
            Optional baseline bytes retained for revert and no-op detection.
        strict : bool, default=False
            Whether to raise `StrParseForgeError` on structural parse errors.

        Returns
        -------
        StrDocumentSession
            Initialized localization document session.

        Raises
        ------
        StrSecurityForgeError
            If `raw_bytes` exceeds `MAX_STR_FILE_SIZE` or SAGE buffer limits.
        StrParseForgeError
            If parsing fails in strict mode or extension is unsupported.
        """
        if len(raw_bytes) > MAX_STR_FILE_SIZE:
            raise StrSecurityForgeError(
                f"Document '{name}' ({len(raw_bytes):,} bytes) exceeds maximum "
                f"allowed STR size ({MAX_STR_FILE_SIZE:,} bytes).",
                name,
            )
        try:
            doc = parse_str(name, strict=strict, file_content=raw_bytes)
        except Exception as exc:
            raise_translated_str_error(exc, f"parse '{name}'")

        line_ending = normalize_line_ending(doc.source_line_ending)
        baseline = original_bytes if original_bytes is not None else bytes(raw_bytes)
        return cls(
            name,
            doc,
            original_bytes=baseline,
            line_ending=line_ending,
        )

    def _rebuild_index(self) -> None:
        """Refresh the `entry_row -> doc_index` table over `StrEntry` items."""
        self._entry_indices = [
            idx for idx, item in enumerate(self._doc) if isinstance(item, StrEntry)
        ]

    def _entry_at(self, row: int) -> tuple[int, StrEntry]:
        """Resolve `(doc_index, StrEntry)` for `row` or raise `StrValidationError`."""
        if row < 0 or row >= len(self._entry_indices):
            raise StrValidationError(f"STR row index {row} is out of bounds.")
        doc_idx = self._entry_indices[row]
        node = self._doc[doc_idx]
        assert isinstance(node, StrEntry)
        return doc_idx, node

    @property
    def name(self) -> str:
        """Document filename or virtual path."""
        return self._name

    @property
    def source_encoding(self) -> str:
        """Detected source character encoding."""
        return self._doc.source_encoding or "utf-8"

    @property
    def line_ending(self) -> LineEnding:
        """Detected line ending style (``"\\r\\n"`` or ``"\\n"``)."""
        return self._line_ending

    @property
    def has_bom(self) -> bool:
        """Whether the parsed source bytes carried a Unicode BOM prefix."""
        return bool(self._doc.has_bom)

    def diagnostics(self) -> tuple[StrDiagnosticInfo, ...]:
        """
        Run `StrDocument.validate()` and return immutable diagnostics.

        Returns
        -------
        tuple[StrDiagnosticInfo, ...]
            Structured parse errors and duplicate-key warnings.

        Raises
        ------
        StrDocumentError
            If native AST validation fails unexpectedly.
        """
        try:
            native_diags = self._doc.validate()
        except Exception as exc:
            raise_translated_str_error(exc, f"validate '{self._name}'")
        return tuple(_str_diagnostic_to_info(item) for item in native_diags)

    @property
    def original_bytes(self) -> bytes:
        """Unmodified baseline bytes retained for revert and no-op detection."""
        return self._original_bytes

    @property
    def errors(self) -> tuple[str, ...]:
        """Lenient parse diagnostics reported by `StrDocument.errors`."""
        return tuple(self._doc.errors)

    @property
    def entries(self) -> tuple[StrEntrySnapshot, ...]:
        """Ordered immutable snapshots for all `StrEntry` rows."""
        result: list[StrEntrySnapshot] = []
        for doc_idx in self._entry_indices:
            item = self._doc[doc_idx]
            if isinstance(item, StrEntry):
                result.append(_entry_to_snapshot(item))
        return tuple(result)

    def duplicate_keys(self) -> tuple[str, ...]:
        """
        Return canonical keys that appear more than once (case-insensitive).

        Returns
        -------
        tuple[str, ...]
            Duplicate ``Category:Identifier`` keys in first-seen order.
        """
        counts: Counter[str] = Counter()
        first_seen: dict[str, str] = {}
        for snap in self.entries:
            lowered = snap.full_key.lower()
            counts[lowered] += 1
            first_seen.setdefault(lowered, snap.full_key)
        return tuple(
            first_seen[lowered] for lowered, count in counts.items() if count > 1
        )

    def edit_entry(self, row: int, snapshot: StrEntrySnapshot) -> None:
        """
        Update the `StrEntry` at `row` atomically from `snapshot`.

        Parameters
        ----------
        row : int
            Zero-based `StrEntry` row index.
        snapshot : StrEntrySnapshot
            Replacement category, identifier, text, and comments.

        Raises
        ------
        StrValidationError
            If `row` is out of bounds or `snapshot.text` contains raw newlines.
        StrSecurityForgeError
            If category or identifier exceeds legacy 32-bit SAGE buffer limits.
        """
        _doc_idx, entry = self._entry_at(row)
        prior_text = entry.get_text("") or ""
        prior = (
            entry.category,
            entry.identifier,
            entry.comment,
            entry.header_comment,
            entry.end_token,
            entry.end_comment,
        )
        try:
            entry.category = snapshot.category
            entry.identifier = snapshot.identifier
            entry.comment = snapshot.comment
            entry.header_comment = snapshot.header_comment
            entry.end_token = snapshot.end_token or DEFAULT_END
            entry.end_comment = snapshot.end_comment
            entry.set_text(snapshot.text)
        except Exception as exc:
            with contextlib.suppress(Exception):
                (
                    entry.category,
                    entry.identifier,
                    entry.comment,
                    entry.header_comment,
                    entry.end_token,
                    entry.end_comment,
                ) = prior
                entry.set_text(prior_text)
            raise_translated_str_error(exc, f"edit STR entry in '{self._name}'")

    def insert_entry(self, row: int, snapshot: StrEntrySnapshot) -> int:
        """
        Insert a new `StrEntry` at entry `row` and return the inserted row.

        Parameters
        ----------
        row : int
            Zero-based `StrEntry` insertion row (``0 <= row <= len(entries)``).
        snapshot : StrEntrySnapshot
            Entry data to insert.

        Returns
        -------
        int
            Inserted `StrEntry` row index.

        Raises
        ------
        StrValidationError
            If `row` is out of bounds or `snapshot` values are invalid.
        """
        if row < 0 or row > len(self._entry_indices):
            raise StrValidationError(f"Insert row {row} is out of bounds.")
        if row == len(self._entry_indices):
            doc_idx = len(self._doc)
        else:
            doc_idx = self._entry_indices[row]
        try:
            entry = _snapshot_to_entry(snapshot)
            self._doc.insert(doc_idx, entry)
        except Exception as exc:
            raise_translated_str_error(exc, f"insert STR entry into '{self._name}'")
        self._rebuild_index()
        return row

    def remove_entry(self, row: int) -> StrEntrySnapshot:
        """
        Remove the `StrEntry` at `row` and return its captured snapshot.

        Parameters
        ----------
        row : int
            Zero-based `StrEntry` row index to remove.

        Returns
        -------
        StrEntrySnapshot
            Snapshot of the removed entry for undo support.

        Raises
        ------
        StrValidationError
            If `row` is out of bounds.
        """
        doc_idx, entry = self._entry_at(row)
        snapshot = _entry_to_snapshot(entry)
        try:
            self._doc.pop(doc_idx)
        except Exception as exc:
            raise_translated_str_error(exc, f"remove STR entry from '{self._name}'")
        self._rebuild_index()
        return snapshot

    def move_entry(self, source_row: int, target_row: int) -> int:
        """
        Move the `StrEntry` from `source_row` to final `target_row`.

        Parameters
        ----------
        source_row : int
            Current zero-based `StrEntry` row index.
        target_row : int
            Destination zero-based `StrEntry` row index.

        Returns
        -------
        int
            Final post-move `StrEntry` row index.

        Raises
        ------
        StrValidationError
            If `source_row` or `target_row` is out of bounds.
        """
        entry_count = len(self._entry_indices)
        if source_row < 0 or source_row >= entry_count:
            raise StrValidationError(f"Source row {source_row} is out of bounds.")
        if target_row < 0 or target_row >= entry_count:
            raise StrValidationError(f"Target row {target_row} is out of bounds.")
        if source_row == target_row:
            return source_row

        src_doc_idx = self._entry_indices[source_row]
        dst_doc_idx = self._entry_indices[target_row]
        try:
            self._doc.move(src_doc_idx, dst_doc_idx)
        except Exception as exc:
            raise_translated_str_error(exc, f"move STR entry in '{self._name}'")
        self._rebuild_index()
        return target_row

    def render(self, options: StrFormatOptionsSpec | None = None) -> str:
        """
        Serialize the current `.str` AST to text.

        Parameters
        ----------
        options : StrFormatOptionsSpec | None, default=None
            Optional formatting rules; defaults to lossless roundtrip output.

        Returns
        -------
        str
            Serialized `.str` source text.
        """
        lotm_opts = options.to_lotm() if options is not None else None
        try:
            return self._doc.print(lotm_opts)
        except Exception as exc:
            raise_translated_str_error(exc, f"render '{self._name}'")

    def serialize_bytes(
        self,
        options: StrFormatOptionsSpec | None = None,
        *,
        encoding: str | None = None,
        line_ending: LineEnding | None = None,
    ) -> tuple[bytes, str | None]:
        """
        Render and encode the current `.str` AST via native `StrDocument.to_bytes()`.

        Parameters
        ----------
        options : StrFormatOptionsSpec | None, default=None
            Optional formatting rules applied during rendering.
        encoding : str | None, default=None
            Target encoding override; defaults to `source_encoding`.
        line_ending : LineEnding | None, default=None
            Target line ending override; defaults to `self.line_ending`.

        Returns
        -------
        tuple[bytes, str | None]
            ``(encoded_bytes, warning_message)`` where `warning_message` is set
            if a legacy codec fell back to UTF-8.

        Raises
        ------
        StrValidationError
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
            raise_translated_str_error(exc, f"serialize '{self._name}'")
        return result.data, result.warning

    def reload_from_bytes(
        self,
        raw_bytes: bytes,
        *,
        update_original: bool = False,
    ) -> None:
        """
        Re-parse `raw_bytes` into a fresh `StrDocument` reclaiming retired nodes.

        Parameters
        ----------
        raw_bytes : bytes
            Serialized `.str` bytes to re-parse.
        update_original : bool, default=False
            When ``True``, updates `original_bytes` and `line_ending`.

        Raises
        ------
        StrSecurityForgeError
            If `raw_bytes` exceeds `MAX_STR_FILE_SIZE`.
        StrDocumentError
            If re-parsing fails.
        """
        if len(raw_bytes) > MAX_STR_FILE_SIZE:
            raise StrSecurityForgeError(
                f"Document '{self._name}' ({len(raw_bytes):,} bytes) exceeds maximum "
                f"allowed STR size ({MAX_STR_FILE_SIZE:,} bytes).",
                self._name,
            )
        try:
            fresh_doc = parse_str(self._name, strict=False, file_content=raw_bytes)
        except Exception as exc:
            raise_translated_str_error(exc, f"reload '{self._name}'")
        self._doc = fresh_doc
        if update_original:
            self._original_bytes = bytes(raw_bytes)
            self._line_ending = normalize_line_ending(fresh_doc.source_line_ending)
        self._rebuild_index()

    def reclaim_retired(self, *, new_original_bytes: bytes | None = None) -> None:
        """
        Reclaim retired `StableVector` entries via C++ `.clone()` without re-parsing.

        Parameters
        ----------
        new_original_bytes : bytes | None, default=None
            Optional baseline bytes to retain (e.g., after a disk save).

        Raises
        ------
        StrDocumentError
            If native AST cloning fails unexpectedly.
        """
        try:
            cloned_doc = self._doc.clone()
        except Exception as exc:
            raise_translated_str_error(exc, f"compact '{self._name}'")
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
        self._rebuild_index()


__all__ = [
    "MAX_STR_FILE_SIZE",
    "StrDiagnosticInfo",
    "StrDocumentSession",
    "StrEntrySnapshot",
    "StrFormatOptionsSpec",
    "StrPreviewSnapshot",
    "build_str_preview_snapshot",
]
