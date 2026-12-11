"""
@file src/lotm_forge/workers/ini_jobs.py
@brief Background QRunnable jobs for INI/INC/STR loading, formatting, saving,
       and staged `.big` patch export.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from lotm_forge.core.errors import (
    ForgeError,
    IniIOError,
    IniSecurityForgeError,
    IniValidationError,
    StrIOError,
    StrSecurityForgeError,
    StrValidationError,
    raise_translated_ini_error,
    raise_translated_str_error,
)
from lotm_forge.core.format_options import (
    IniFormatOptionsSpec,
    LineEnding,
    StrFormatOptionsSpec,
    apply_line_ending,
    encode_document_text,
)
from lotm_forge.core.ini_document import (
    MAX_INI_FILE_SIZE,
    IniDiagnosticInfo,
    IniDocumentSession,
)
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.paths import normalize_virtual_path, resolve_path
from lotm_forge.core.pipeline import StagedEntry, export_staged_archive
from lotm_forge.core.session import (
    ArchiveSessionProtocol,
    BigArchiveSession,
    ProgressCallback,
)
from lotm_forge.core.str_document import MAX_STR_FILE_SIZE, StrDocumentSession

from .job_manager import DEFAULT_PROGRESS_INTERVAL_SEC, BaseJob, JobCategory

type DocumentKind = Literal["ini", "str"]
type DocumentSession = IniDocumentSession | StrDocumentSession
type ArchiveExportSource = (
    str | os.PathLike[str] | BigArchiveSession | BigOverlaySession
)


class ExportStagedPatchCallable(Protocol):
    """Callable protocol matching `lotm_forge.core.pipeline.export_staged_archive`."""

    def __call__(
        self,
        source: ArchiveExportSource,
        staged: Sequence[StagedEntry],
        output_file: str | os.PathLike[str],
        /,
        *,
        patch_only: bool,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        """Export staged edits to `output_file` and return the resolved path."""
        ...


@dataclass(frozen=True, slots=True)
class OpenIniResult:
    """
    Result emitted by `OpenIniDocumentJob`.

    Attributes
    ----------
    session : IniDocumentSession
        Parsed INI/INC session ready for attachment to an editor tab.
    formatted_text : str
        Initial rendered preview text using the requested format options.
    diagnostics : tuple[IniDiagnosticInfo, ...]
        Initial structural diagnostics from `ConstructFile.validate()`.
    """

    session: IniDocumentSession
    formatted_text: str
    diagnostics: tuple[IniDiagnosticInfo, ...]


@dataclass(frozen=True, slots=True)
class OpenStrResult:
    """
    Result emitted by `OpenStrDocumentJob`.

    Attributes
    ----------
    session : StrDocumentSession
        Parsed STR localization session ready for attachment to an editor tab.
    formatted_text : str
        Initial rendered preview text using the requested format options.
    errors : tuple[str, ...]
        Parse errors recorded by `StrDocument.errors` in lenient mode.
    """

    session: StrDocumentSession
    formatted_text: str
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FormatIniResult:
    """
    Result emitted by `FormatIniJob` from immutable source bytes.

    Attributes
    ----------
    revision : int
        Document edit revision supplied when scheduling this formatting job.
    formatted_text : str
        Formatted document text (normalized with ``\\n`` line endings).
    formatted_bytes : bytes
        Encoded bytes with document line endings ready for snapshot reload.
    encoding_warning : str | None
        Explicit warning if encoding fell back from legacy codec to UTF-8.
    session : IniDocumentSession
        Freshly parsed session constructed off the UI thread.
    """

    revision: int
    formatted_text: str
    formatted_bytes: bytes
    encoding_warning: str | None
    session: IniDocumentSession


@dataclass(frozen=True, slots=True)
class FormatStrResult:
    """
    Result emitted by `FormatStrJob` from immutable source bytes.

    Attributes
    ----------
    revision : int
        Document edit revision supplied when scheduling this formatting job.
    formatted_text : str
        Formatted document text (normalized with ``\\n`` line endings).
    formatted_bytes : bytes
        Encoded bytes with document line endings ready for snapshot reload.
    encoding_warning : str | None
        Explicit warning if encoding fell back from legacy codec to UTF-8.
    session : StrDocumentSession
        Freshly parsed localization session constructed off the UI thread.
    """

    revision: int
    formatted_text: str
    formatted_bytes: bytes
    encoding_warning: str | None
    session: StrDocumentSession


@dataclass(frozen=True, slots=True)
class SaveDocumentResult:
    """
    Result emitted by `SaveDocumentJob` after atomic disk persistence.

    Attributes
    ----------
    revision : int
        Document edit revision captured when the save job was submitted.
    file_path : pathlib.Path
        Resolved filesystem path written atomically.
    bytes_written : int
        Total byte length written to `file_path`.
    session : IniDocumentSession | StrDocumentSession
        Freshly re-parsed document session for `StableVector` reclamation.
    """

    revision: int
    file_path: Path
    bytes_written: int
    session: DocumentSession


@dataclass(frozen=True, slots=True)
class ExportStagedPatchResult:
    """
    Result emitted by `ExportStagedPatchJob`.

    Attributes
    ----------
    output_file : pathlib.Path
        Resolved filesystem path of the created `.big` archive.
    patch_only : bool
        Whether a minimal delta patch (`True`) or full rebuilt `.big` was written.
    entry_count : int
        Number of staged virtual entries packed into `output_file`.
    """

    output_file: Path
    patch_only: bool
    entry_count: int


def _read_bounded_archive_bytes(
    session: ArchiveSessionProtocol,
    entry_name: str,
    max_bytes: int,
    *,
    kind_label: str,
    security_error_cls: type[ForgeError],
) -> bytes:
    """Read `entry_name` via bounded preview, rejecting truncated oversized payloads."""
    payload = session.read_preview(entry_name, max_bytes)
    if payload.truncated:
        raise security_error_cls(
            f"Entry '{entry_name}' ({payload.total_size:,} bytes) exceeds maximum "
            f"allowed {kind_label} size ({max_bytes:,} bytes).",
            entry_name,
        )
    return payload.data


def _short_entry_label(name: str) -> str:
    """Return the final virtual path segment for OS-independent job labels."""
    segments = normalize_virtual_path(name)
    return segments[-1] if segments else name


def _read_bounded_disk_bytes(
    file_path: Path,
    max_bytes: int,
    *,
    kind_label: str,
    security_error_cls: type[ForgeError],
    io_error_cls: type[ForgeError],
) -> bytes:
    """Read `file_path` after verifying regular file status and pre-read byte limit."""
    if not file_path.is_file():
        raise io_error_cls(
            f"{kind_label} file not found: '{file_path}'.",
            str(file_path),
        )
    file_size = file_path.stat().st_size
    if file_size > max_bytes:
        raise security_error_cls(
            f"File '{file_path.name}' ({file_size:,} bytes) exceeds maximum allowed "
            f"{kind_label} size ({max_bytes:,} bytes).",
            str(file_path),
        )
    with file_path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise security_error_cls(
            f"File '{file_path.name}' exceeds maximum allowed "
            f"{kind_label} size ({max_bytes:,} bytes).",
            str(file_path),
        )
    return data


def _infer_doc_kind(file_path: Path, doc_kind: DocumentKind | None) -> DocumentKind:
    """Infer `'ini'` or `'str'` from `file_path` suffix when `doc_kind` is omitted."""
    if doc_kind is not None:
        return doc_kind
    ext = file_path.suffix.lower()
    if ext == ".str":
        return "str"
    if ext in (".ini", ".inc"):
        return "ini"
    raise IniValidationError(
        f"Unsupported config file extension '{file_path.suffix or '<none>'}'.",
        str(file_path),
    )


def _atomic_write_bytes(target_path: Path, payload: bytes) -> int:
    """Write `payload` to `target_path` atomically via temp file, fsync, and replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            delete=False,
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None
        return len(payload)
    except BaseException:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        raise


class OpenIniDocumentJob(BaseJob):
    """
    Background job loading and parsing an INI/INC file from disk, archive, or stage.

    Parameters
    ----------
    file_path : str | os.PathLike[str] | None, default=None
        Disk path when opening a filesystem `.ini`/`.inc` file.
    session : ArchiveSessionProtocol | None, default=None
        Open archive or overlay session leased when reading `entry_name`.
    entry_name : str, default=""
        Virtual archive entry path or logical filename label.
    staged_bytes : bytes | None, default=None
        Optional staged bytes already edited in `StagedPatchStore`.
    original_bytes : bytes | None, default=None
        Optional baseline bytes paired with `staged_bytes` for Revert support.
    format_options : IniFormatOptionsSpec | None, default=None
        Formatting specification used to render initial preview text.
    strict : bool, default=False
        Whether structural parse errors abort opening cleanly.
    description : str | None, default=None
        Optional custom job description for task/progress logging.
    """

    def __init__(
        self,
        file_path: str | os.PathLike[str] | None = None,
        *,
        session: ArchiveSessionProtocol | None = None,
        entry_name: str = "",
        staged_bytes: bytes | None = None,
        original_bytes: bytes | None = None,
        format_options: IniFormatOptionsSpec | None = None,
        strict: bool = False,
        description: str | None = None,
    ) -> None:
        self._file_path = Path(file_path) if file_path is not None else None
        self._archive_session = session
        self._entry_name = entry_name or (
            self._file_path.name if self._file_path is not None else ""
        )
        if self._file_path is None and (
            (session is None and staged_bytes is None) or not self._entry_name
        ):
            raise ValueError(
                "OpenIniDocumentJob requires file_path or "
                "(session/staged_bytes + entry_name)."
            )
        self._staged_bytes = bytes(staged_bytes) if staged_bytes is not None else None
        self._original_bytes = (
            bytes(original_bytes) if original_bytes is not None else None
        )
        self._format_options = format_options
        self._strict = strict
        label = description or f"open '{_short_entry_label(self._entry_name)}'"
        super().__init__(
            label,
            session=session,
            category=JobCategory.USER,
        )

    def execute(self) -> OpenIniResult:
        """Load INI/INC bytes off-thread, parse AST, and collect diagnostics."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        if self._staged_bytes is not None:
            if len(self._staged_bytes) > MAX_INI_FILE_SIZE:
                raise IniSecurityForgeError(
                    f"Staged INI/INC '{self._entry_name}' exceeds "
                    f"{MAX_INI_FILE_SIZE:,} bytes.",
                    self._entry_name,
                )
            baseline = self._original_bytes
            if baseline is None and self._archive_session is not None:
                baseline = _read_bounded_archive_bytes(
                    self._archive_session,
                    self._entry_name,
                    MAX_INI_FILE_SIZE,
                    kind_label="INI/INC",
                    security_error_cls=IniSecurityForgeError,
                )
            elif baseline is None and self._file_path is not None:
                try:
                    baseline = _read_bounded_disk_bytes(
                        self._file_path,
                        MAX_INI_FILE_SIZE,
                        kind_label="INI/INC",
                        security_error_cls=IniSecurityForgeError,
                        io_error_cls=IniIOError,
                    )
                except OSError as exc:
                    raise_translated_ini_error(exc, f"read '{self._file_path.name}'")
            if baseline is None:
                baseline = self._staged_bytes
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            doc_session = IniDocumentSession.from_bytes(
                self._entry_name,
                self._staged_bytes,
                original_bytes=baseline,
                strict=self._strict,
            )
        elif self._file_path is not None:
            doc_session = IniDocumentSession.from_disk(
                self._file_path,
                strict=self._strict,
            )
        else:
            assert self._archive_session is not None
            raw_bytes = _read_bounded_archive_bytes(
                self._archive_session,
                self._entry_name,
                MAX_INI_FILE_SIZE,
                kind_label="INI/INC",
                security_error_cls=IniSecurityForgeError,
            )
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            doc_session = IniDocumentSession.from_bytes(
                self._entry_name,
                raw_bytes,
                original_bytes=raw_bytes,
                strict=self._strict,
            )

        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        formatted_text = doc_session.render(self._format_options)
        diagnostics = doc_session.diagnostics()
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return OpenIniResult(
            session=doc_session,
            formatted_text=formatted_text,
            diagnostics=diagnostics,
        )


class OpenStrDocumentJob(BaseJob):
    """
    Background job loading and parsing a `.str` localization file off-thread.

    Parameters
    ----------
    file_path : str | os.PathLike[str] | None, default=None
        Disk path when opening a filesystem `.str` file.
    session : ArchiveSessionProtocol | None, default=None
        Open archive or overlay session leased when reading `entry_name`.
    entry_name : str, default=""
        Virtual archive entry path or logical filename label.
    staged_bytes : bytes | None, default=None
        Optional staged bytes already edited in `StagedPatchStore`.
    original_bytes : bytes | None, default=None
        Optional baseline bytes paired with `staged_bytes` for Revert support.
    format_options : StrFormatOptionsSpec | None, default=None
        Formatting specification used to render initial preview text.
    strict : bool, default=False
        Whether structural parse errors abort opening cleanly.
    description : str | None, default=None
        Optional custom job description for task/progress logging.
    """

    def __init__(
        self,
        file_path: str | os.PathLike[str] | None = None,
        *,
        session: ArchiveSessionProtocol | None = None,
        entry_name: str = "",
        staged_bytes: bytes | None = None,
        original_bytes: bytes | None = None,
        format_options: StrFormatOptionsSpec | None = None,
        strict: bool = False,
        description: str | None = None,
    ) -> None:
        self._file_path = Path(file_path) if file_path is not None else None
        self._archive_session = session
        self._entry_name = entry_name or (
            self._file_path.name if self._file_path is not None else ""
        )
        if self._file_path is None and (
            (session is None and staged_bytes is None) or not self._entry_name
        ):
            raise ValueError(
                "OpenStrDocumentJob requires file_path or "
                "(session/staged_bytes + entry_name)."
            )
        self._staged_bytes = bytes(staged_bytes) if staged_bytes is not None else None
        self._original_bytes = (
            bytes(original_bytes) if original_bytes is not None else None
        )
        self._format_options = format_options
        self._strict = strict
        label = description or f"open '{_short_entry_label(self._entry_name)}'"
        super().__init__(
            label,
            session=session,
            category=JobCategory.USER,
        )

    def execute(self) -> OpenStrResult:
        """Load `.str` bytes off-thread, parse entries, and render preview text."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        if self._staged_bytes is not None:
            if len(self._staged_bytes) > MAX_STR_FILE_SIZE:
                raise StrSecurityForgeError(
                    f"Staged STR '{self._entry_name}' exceeds "
                    f"{MAX_STR_FILE_SIZE:,} bytes.",
                    self._entry_name,
                )
            baseline = self._original_bytes
            if baseline is None and self._archive_session is not None:
                baseline = _read_bounded_archive_bytes(
                    self._archive_session,
                    self._entry_name,
                    MAX_STR_FILE_SIZE,
                    kind_label="STR",
                    security_error_cls=StrSecurityForgeError,
                )
            elif baseline is None and self._file_path is not None:
                try:
                    baseline = _read_bounded_disk_bytes(
                        self._file_path,
                        MAX_STR_FILE_SIZE,
                        kind_label="STR",
                        security_error_cls=StrSecurityForgeError,
                        io_error_cls=StrIOError,
                    )
                except OSError as exc:
                    raise_translated_str_error(exc, f"read '{self._file_path.name}'")
            if baseline is None:
                baseline = self._staged_bytes
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            doc_session = StrDocumentSession.from_bytes(
                self._entry_name,
                self._staged_bytes,
                original_bytes=baseline,
                strict=self._strict,
            )
        elif self._file_path is not None:
            doc_session = StrDocumentSession.from_disk(
                self._file_path,
                strict=self._strict,
            )
        else:
            assert self._archive_session is not None
            raw_bytes = _read_bounded_archive_bytes(
                self._archive_session,
                self._entry_name,
                MAX_STR_FILE_SIZE,
                kind_label="STR",
                security_error_cls=StrSecurityForgeError,
            )
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            doc_session = StrDocumentSession.from_bytes(
                self._entry_name,
                raw_bytes,
                original_bytes=raw_bytes,
                strict=self._strict,
            )

        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        formatted_text = doc_session.render(self._format_options)
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return OpenStrResult(
            session=doc_session,
            formatted_text=formatted_text,
            errors=doc_session.errors,
        )


class FormatIniJob(BaseJob):
    """
    Background job rendering formatted INI/INC text and bytes from immutable data.

    Constructs a fresh `IniDocumentSession` on the worker thread rather than
    sharing a live mutable `ConstructFile` across threads.

    Parameters
    ----------
    name : str
        Filename or virtual entry path determining `.ini` vs `.inc` parsing rules.
    raw_bytes : bytes
        Immutable serialized source bytes at `revision`.
    options : IniFormatOptionsSpec
        Formatting options applied during rendering.
    revision : int
        Editor document revision checked by the UI before applying results.
    encoding : str | None, default=None
        Target text encoding override (defaults to detected `source_encoding`).
    line_ending : LineEnding | None, default=None
        Explicit target line ending (defaults to `raw_bytes` detected ending).
    original_bytes : bytes | None, default=None
        Baseline bytes preserved on the returned fresh `IniDocumentSession`.
    category : JobCategory, default=JobCategory.BACKGROUND
        Execution category (`BACKGROUND` for preview; `USER` for explicit format).
    """

    def __init__(
        self,
        name: str,
        raw_bytes: bytes,
        options: IniFormatOptionsSpec,
        revision: int,
        *,
        encoding: str | None = None,
        line_ending: LineEnding | None = None,
        original_bytes: bytes | None = None,
        category: JobCategory = JobCategory.BACKGROUND,
    ) -> None:
        self._name = name
        self._raw_bytes = bytes(raw_bytes)
        self._options = options
        self._revision = revision
        self._encoding = encoding
        self._line_ending = line_ending
        self._original_bytes = (
            bytes(original_bytes) if original_bytes is not None else None
        )
        super().__init__(
            f"format '{_short_entry_label(name)}'",
            category=category,
        )

    @property
    def revision(self) -> int:
        """Revision counter captured when this job was created."""
        return self._revision

    def execute(self) -> FormatIniResult:
        """Parse immutable bytes on the worker thread and produce formatted output."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        parsed = IniDocumentSession.from_bytes(
            self._name,
            self._raw_bytes,
            original_bytes=self._original_bytes,
            strict=False,
        )
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        formatted_text = parsed.render(self._options)
        target_ending = (
            self._line_ending if self._line_ending is not None else parsed.line_ending
        )
        target_encoding = (
            self._encoding if self._encoding is not None else parsed.source_encoding
        )
        try:
            formatted_bytes, warning = encode_document_text(
                apply_line_ending(formatted_text, target_ending),
                target_encoding,
            )
        except LookupError as exc:
            raise IniValidationError(
                f"Unsupported text encoding '{target_encoding}'.",
                str(exc),
            ) from exc

        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        fresh_session = IniDocumentSession.from_bytes(
            self._name,
            formatted_bytes,
            original_bytes=parsed.original_bytes,
            strict=False,
        )
        return FormatIniResult(
            revision=self._revision,
            formatted_text=formatted_text,
            formatted_bytes=formatted_bytes,
            encoding_warning=warning,
            session=fresh_session,
        )


class FormatStrJob(BaseJob):
    """
    Background job rendering formatted `.str` text and bytes from immutable data.

    Parameters
    ----------
    name : str
        Filename or virtual entry path ending with `.str`.
    raw_bytes : bytes
        Immutable serialized source bytes at `revision`.
    options : StrFormatOptionsSpec
        Formatting options applied during rendering.
    revision : int
        Editor document revision checked by the UI before applying results.
    encoding : str | None, default=None
        Target text encoding override (defaults to detected `source_encoding`).
    line_ending : LineEnding | None, default=None
        Explicit target line ending (defaults to `raw_bytes` detected ending).
    original_bytes : bytes | None, default=None
        Baseline bytes preserved on the returned fresh `StrDocumentSession`.
    category : JobCategory, default=JobCategory.BACKGROUND
        Execution category (`BACKGROUND` for preview; `USER` for explicit format).
    """

    def __init__(
        self,
        name: str,
        raw_bytes: bytes,
        options: StrFormatOptionsSpec,
        revision: int,
        *,
        encoding: str | None = None,
        line_ending: LineEnding | None = None,
        original_bytes: bytes | None = None,
        category: JobCategory = JobCategory.BACKGROUND,
    ) -> None:
        self._name = name
        self._raw_bytes = bytes(raw_bytes)
        self._options = options
        self._revision = revision
        self._encoding = encoding
        self._line_ending = line_ending
        self._original_bytes = (
            bytes(original_bytes) if original_bytes is not None else None
        )
        super().__init__(
            f"format '{_short_entry_label(name)}'",
            category=category,
        )

    @property
    def revision(self) -> int:
        """Revision counter captured when this job was created."""
        return self._revision

    def execute(self) -> FormatStrResult:
        """Parse immutable STR bytes off-thread and render formatted output."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        parsed = StrDocumentSession.from_bytes(
            self._name,
            self._raw_bytes,
            original_bytes=self._original_bytes,
            strict=False,
        )
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        formatted_text = parsed.render(self._options)
        target_ending = (
            self._line_ending if self._line_ending is not None else parsed.line_ending
        )
        target_encoding = (
            self._encoding if self._encoding is not None else parsed.source_encoding
        )
        try:
            formatted_bytes, warning = encode_document_text(
                apply_line_ending(formatted_text, target_ending),
                target_encoding,
            )
        except LookupError as exc:
            raise StrValidationError(
                f"Unsupported text encoding '{target_encoding}'.",
                str(exc),
            ) from exc

        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        fresh_session = StrDocumentSession.from_bytes(
            self._name,
            formatted_bytes,
            original_bytes=parsed.original_bytes,
            strict=False,
        )
        return FormatStrResult(
            revision=self._revision,
            formatted_text=formatted_text,
            formatted_bytes=formatted_bytes,
            encoding_warning=warning,
            session=fresh_session,
        )


class SaveDocumentJob(BaseJob):
    """
    Background job validating and atomically saving `.ini`, `.inc`, or `.str` bytes.

    Parameters
    ----------
    file_path : str | os.PathLike[str]
        Destination filesystem path written atomically.
    serialized_bytes : bytes
        Pre-serialized immutable payload bytes captured on the UI thread.
    revision : int
        Document edit revision checked by the caller before marking clean.
    doc_kind : DocumentKind | None, default=None
        Explicit `'ini'` or `'str'` kind; inferred from `file_path` suffix if omitted.
    strict : bool, default=False
        Whether structural parse issues block re-parsing `fresh_session`.
    """

    def __init__(
        self,
        file_path: str | os.PathLike[str],
        serialized_bytes: bytes,
        revision: int,
        *,
        doc_kind: DocumentKind | None = None,
        strict: bool = False,
    ) -> None:
        self._file_path = Path(file_path)
        self._serialized_bytes = bytes(serialized_bytes)
        self._revision = revision
        self._doc_kind = _infer_doc_kind(self._file_path, doc_kind)
        self._strict = strict
        super().__init__(
            f"save '{self._file_path.name}'",
            category=JobCategory.USER,
        )

    @property
    def file_path(self) -> Path:
        """Target destination path for this save job."""
        return self._file_path

    @property
    def revision(self) -> int:
        """Revision counter captured when saving was requested."""
        return self._revision

    def execute(self) -> SaveDocumentResult:
        """Validate payload bytes, rebuild fresh session, and write atomically."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        target_name = self._file_path.name or f"document.{self._doc_kind}"
        fresh_session: DocumentSession
        if self._doc_kind == "ini":
            fresh_session = IniDocumentSession.from_bytes(
                target_name,
                self._serialized_bytes,
                original_bytes=self._serialized_bytes,
                strict=self._strict,
            )
        else:
            fresh_session = StrDocumentSession.from_bytes(
                target_name,
                self._serialized_bytes,
                original_bytes=self._serialized_bytes,
                strict=self._strict,
            )

        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        try:
            bytes_written = _atomic_write_bytes(
                self._file_path,
                self._serialized_bytes,
            )
        except OSError as exc:
            if self._doc_kind == "ini":
                raise_translated_ini_error(exc, f"save '{self._file_path.name}'")
            raise_translated_str_error(exc, f"save '{self._file_path.name}'")

        return SaveDocumentResult(
            revision=self._revision,
            file_path=resolve_path(self._file_path),
            bytes_written=bytes_written,
            session=fresh_session,
        )


class ExportStagedPatchJob(BaseJob):
    """
    Background job exporting staged edits into a delta patch or rebuilt `.big`.

    Parameters
    ----------
    source : ArchiveExportSource
        Originating `.big` path or open `BigArchiveSession` / `BigOverlaySession`.
    staged : Sequence[StagedEntry]
        Snapshot of staged edits to write via `lotm.pipeline.ArchiveEditor`.
    output_file : str | os.PathLike[str]
        Destination `.big` archive path.
    patch_only : bool
        When ``True``, writes a minimal delta patch; when ``False``, streams
        untouched base entries alongside staged edits.
    export_fn : ExportStagedPatchCallable | None, default=None
        Optional callable override for deterministic unit testing.
    progress_interval_sec : float, default=DEFAULT_PROGRESS_INTERVAL_SEC
        Minimum interval in seconds between emitted progress updates.
    clock : Callable[[], float] | None, default=None
        Optional monotonic clock override for deterministic throttling tests.
    """

    def __init__(
        self,
        source: ArchiveExportSource,
        staged: Sequence[StagedEntry],
        output_file: str | os.PathLike[str],
        *,
        patch_only: bool,
        export_fn: ExportStagedPatchCallable | None = None,
        progress_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        clock: Callable[[], float] | None = None,
    ) -> None:
        leased: tuple[ArchiveSessionProtocol, ...]
        if isinstance(source, (str, os.PathLike)):
            self._source: ArchiveExportSource = Path(source)
            leased = ()
        else:
            self._source = source
            leased = (source,)
        self._staged = tuple(staged)
        self._output_file = Path(output_file)
        self._patch_only = patch_only
        self._export_fn: ExportStagedPatchCallable = (
            export_fn if export_fn is not None else export_staged_archive
        )
        super().__init__(
            f"export staged '{self._output_file.name}'",
            sessions=leased,
            category=JobCategory.USER,
            progress_interval_sec=progress_interval_sec,
            clock=clock,
        )

    def execute(self) -> ExportStagedPatchResult:
        """Export staged entries with throttled progress and cooperative cancel."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        resolved_out = self._export_fn(
            self._source,
            self._staged,
            self._output_file,
            patch_only=self._patch_only,
            progress_callback=self.make_progress_callback(),
        )
        return ExportStagedPatchResult(
            output_file=resolved_out,
            patch_only=self._patch_only,
            entry_count=len(self._staged),
        )


__all__ = [
    "ArchiveExportSource",
    "DocumentKind",
    "DocumentSession",
    "ExportStagedPatchCallable",
    "ExportStagedPatchJob",
    "ExportStagedPatchResult",
    "FormatIniJob",
    "FormatIniResult",
    "FormatStrJob",
    "FormatStrResult",
    "OpenIniDocumentJob",
    "OpenIniResult",
    "OpenStrDocumentJob",
    "OpenStrResult",
    "SaveDocumentJob",
    "SaveDocumentResult",
]
