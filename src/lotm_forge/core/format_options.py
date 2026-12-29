"""
@file src/lotm_forge/core/format_options.py
@brief Pure-Python INI/INC and STR format presets and option specs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from lotm.ini import IniFormatOptions
from lotm.strings import StrFormatOptions

DEFAULT_INDENT = "    "
type LineEnding = Literal["\r\n", "\n"]


class FormatPreset(StrEnum):
    """Serialization formatting preset for INI/INC and STR documents."""

    PRESERVE = "preserve"
    CANONICAL = "canonical"


def _coerce_indent(raw: object, fallback: str) -> str:
    """Validate and coerce an indentation string from untrusted payloads."""
    if isinstance(raw, str) and raw and len(raw) <= 16 and not raw.strip(" \t"):
        return raw
    return fallback


def _coerce_bool(raw: object, fallback: bool) -> bool:
    """Return a boolean field or fall back when type does not match."""
    return raw if isinstance(raw, bool) else fallback


@dataclass(frozen=True, slots=True)
class IniFormatOptionsSpec:
    """
    Immutable pure-Python specification mirroring `lotm.ini.IniFormatOptions`.

    Attributes
    ----------
    indent : str, default="    "
        Indentation unit per nesting level.
    enforce_equals : bool, default=False
        Emit ``=`` on delimiters that canonically expect an equals sign.
    normalize_end_tokens : bool, default=False
        Normalize closing keywords to ``"End"`` / ``"EndScript"``.
    normalize_header_spacing : bool, default=False
        Collapse extra internal whitespace in block and script headers.
    normalize_statement_equals : bool, default=False
        Normalize spacing around ``=`` in key-value statements.
    normalize_comments : bool, default=False
        Normalize comment prefixes to canonical ``; ``.
    coalesce_blank_lines : bool, default=False
        Collapse consecutive blank lines into a single blank line.
    """

    indent: str = DEFAULT_INDENT
    enforce_equals: bool = False
    normalize_end_tokens: bool = False
    normalize_header_spacing: bool = False
    normalize_statement_equals: bool = False
    normalize_comments: bool = False
    coalesce_blank_lines: bool = False

    def __post_init__(self) -> None:
        if not self.indent or self.indent.strip(" \t"):
            raise ValueError("indent must be a non-empty string of spaces or tabs.")

    @classmethod
    def canonical(cls, *, indent: str = DEFAULT_INDENT) -> IniFormatOptionsSpec:
        """
        Return the canonical formatting specification matching `--canonical`.

        Parameters
        ----------
        indent : str, default="    "
            Indentation unit per nesting level.

        Returns
        -------
        IniFormatOptionsSpec
            Options spec with all canonical INI normalization flags enabled.
        """
        return cls(
            indent=indent,
            enforce_equals=True,
            normalize_end_tokens=True,
            normalize_header_spacing=True,
            normalize_statement_equals=True,
            normalize_comments=True,
            coalesce_blank_lines=True,
        )

    @classmethod
    def from_preset(
        cls,
        preset: FormatPreset,
        *,
        indent: str = DEFAULT_INDENT,
    ) -> IniFormatOptionsSpec:
        """
        Construct an `IniFormatOptionsSpec` from a named `FormatPreset`.

        Parameters
        ----------
        preset : FormatPreset
            Preset selector (`PRESERVE` or `CANONICAL`).
        indent : str, default="    "
            Indentation unit per nesting level.

        Returns
        -------
        IniFormatOptionsSpec
            Constructed formatting specification.
        """
        if preset == FormatPreset.CANONICAL:
            return cls.canonical(indent=indent)
        return cls(indent=indent)

    @classmethod
    def from_lotm(cls, options: IniFormatOptions) -> IniFormatOptionsSpec:
        """
        Convert a native `lotm.ini.IniFormatOptions` into a pure-Python spec.

        Parameters
        ----------
        options : lotm.ini.IniFormatOptions
            Native `lotm.ini` options object.

        Returns
        -------
        IniFormatOptionsSpec
            Equivalent immutable pure-Python options specification.
        """
        return cls(
            indent=options.indent,
            enforce_equals=options.enforce_equals,
            normalize_end_tokens=options.normalize_end_tokens,
            normalize_header_spacing=options.normalize_header_spacing,
            normalize_statement_equals=options.normalize_statement_equals,
            normalize_comments=options.normalize_comments,
            coalesce_blank_lines=options.coalesce_blank_lines,
        )

    def to_lotm(self) -> IniFormatOptions:
        """Convert this specification into a native `lotm.ini.IniFormatOptions`."""
        return IniFormatOptions(
            indent=self.indent,
            enforce_equals=self.enforce_equals,
            normalize_end_tokens=self.normalize_end_tokens,
            normalize_header_spacing=self.normalize_header_spacing,
            normalize_statement_equals=self.normalize_statement_equals,
            normalize_comments=self.normalize_comments,
            coalesce_blank_lines=self.coalesce_blank_lines,
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize options into a JSON-compatible dictionary."""
        return {
            "indent": self.indent,
            "enforce_equals": self.enforce_equals,
            "normalize_end_tokens": self.normalize_end_tokens,
            "normalize_header_spacing": self.normalize_header_spacing,
            "normalize_statement_equals": self.normalize_statement_equals,
            "normalize_comments": self.normalize_comments,
            "coalesce_blank_lines": self.coalesce_blank_lines,
        }

    @classmethod
    def from_dict(
        cls,
        payload: object,
        default: IniFormatOptionsSpec | None = None,
    ) -> IniFormatOptionsSpec:
        """
        Deserialize options from untrusted JSON with bounded field coercion.

        Parameters
        ----------
        payload : object
            Decoded JSON value expected to be a mapping of option fields.
        default : IniFormatOptionsSpec | None, default=None
            Fallback specification when `payload` is invalid or incomplete.

        Returns
        -------
        IniFormatOptionsSpec
            Validated formatting specification.
        """
        base = default if default is not None else cls()
        if not isinstance(payload, dict):
            return base
        return cls(
            indent=_coerce_indent(payload.get("indent"), base.indent),
            enforce_equals=_coerce_bool(
                payload.get("enforce_equals"),
                base.enforce_equals,
            ),
            normalize_end_tokens=_coerce_bool(
                payload.get("normalize_end_tokens"),
                base.normalize_end_tokens,
            ),
            normalize_header_spacing=_coerce_bool(
                payload.get("normalize_header_spacing"),
                base.normalize_header_spacing,
            ),
            normalize_statement_equals=_coerce_bool(
                payload.get("normalize_statement_equals"),
                base.normalize_statement_equals,
            ),
            normalize_comments=_coerce_bool(
                payload.get("normalize_comments"),
                base.normalize_comments,
            ),
            coalesce_blank_lines=_coerce_bool(
                payload.get("coalesce_blank_lines"),
                base.coalesce_blank_lines,
            ),
        )


@dataclass(frozen=True, slots=True)
class StrFormatOptionsSpec:
    """
    Immutable pure-Python specification mirroring `lotm.strings.StrFormatOptions`.

    Attributes
    ----------
    indent : str, default="    "
        Indentation unit for `.str` entry body lines.
    normalize_end_tokens : bool, default=False
        Normalize entry closing tokens to ``"End"``.
    normalize_header_spacing : bool, default=False
        Collapse extra internal whitespace in entry headers.
    normalize_comments : bool, default=False
        Normalize comment prefixes to canonical ``; ``.
    coalesce_blank_lines : bool, default=False
        Collapse consecutive blank lines into a single blank line.
    """

    indent: str = DEFAULT_INDENT
    normalize_end_tokens: bool = False
    normalize_header_spacing: bool = False
    normalize_comments: bool = False
    coalesce_blank_lines: bool = False

    def __post_init__(self) -> None:
        if not self.indent or self.indent.strip(" \t"):
            raise ValueError("indent must be a non-empty string of spaces or tabs.")

    @classmethod
    def canonical(cls, *, indent: str = DEFAULT_INDENT) -> StrFormatOptionsSpec:
        """
        Return the canonical formatting specification matching `--canonical`.

        Parameters
        ----------
        indent : str, default="    "
            Indentation unit for `.str` entry body lines.

        Returns
        -------
        StrFormatOptionsSpec
            Options spec with all canonical `.str` normalization flags enabled.
        """
        return cls(
            indent=indent,
            normalize_end_tokens=True,
            normalize_header_spacing=True,
            normalize_comments=True,
            coalesce_blank_lines=True,
        )

    @classmethod
    def from_preset(
        cls,
        preset: FormatPreset,
        *,
        indent: str = DEFAULT_INDENT,
    ) -> StrFormatOptionsSpec:
        """
        Construct a `StrFormatOptionsSpec` from a named `FormatPreset`.

        Parameters
        ----------
        preset : FormatPreset
            Preset selector (`PRESERVE` or `CANONICAL`).
        indent : str, default="    "
            Indentation unit for `.str` entry body lines.

        Returns
        -------
        StrFormatOptionsSpec
            Constructed formatting specification.
        """
        if preset == FormatPreset.CANONICAL:
            return cls.canonical(indent=indent)
        return cls(indent=indent)

    @classmethod
    def from_lotm(cls, options: StrFormatOptions) -> StrFormatOptionsSpec:
        """
        Convert a native `lotm.strings.StrFormatOptions` into a spec.

        Parameters
        ----------
        options : lotm.strings.StrFormatOptions
            Native `lotm.strings` options object.

        Returns
        -------
        StrFormatOptionsSpec
            Equivalent immutable pure-Python options specification.
        """
        return cls(
            indent=options.indent,
            normalize_end_tokens=options.normalize_end_tokens,
            normalize_header_spacing=options.normalize_header_spacing,
            normalize_comments=options.normalize_comments,
            coalesce_blank_lines=options.coalesce_blank_lines,
        )

    def to_lotm(self) -> StrFormatOptions:
        """Convert this specification into a native `lotm.strings.StrFormatOptions`."""
        return StrFormatOptions(
            indent=self.indent,
            normalize_end_tokens=self.normalize_end_tokens,
            normalize_header_spacing=self.normalize_header_spacing,
            normalize_comments=self.normalize_comments,
            coalesce_blank_lines=self.coalesce_blank_lines,
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize options into a JSON-compatible dictionary."""
        return {
            "indent": self.indent,
            "normalize_end_tokens": self.normalize_end_tokens,
            "normalize_header_spacing": self.normalize_header_spacing,
            "normalize_comments": self.normalize_comments,
            "coalesce_blank_lines": self.coalesce_blank_lines,
        }

    @classmethod
    def from_dict(
        cls,
        payload: object,
        default: StrFormatOptionsSpec | None = None,
    ) -> StrFormatOptionsSpec:
        """
        Deserialize options from untrusted JSON with bounded field coercion.

        Parameters
        ----------
        payload : object
            Decoded JSON value expected to be a mapping of option fields.
        default : StrFormatOptionsSpec | None, default=None
            Fallback specification when `payload` is invalid or incomplete.

        Returns
        -------
        StrFormatOptionsSpec
            Validated formatting specification.
        """
        base = default if default is not None else cls()
        if not isinstance(payload, dict):
            return base
        return cls(
            indent=_coerce_indent(payload.get("indent"), base.indent),
            normalize_end_tokens=_coerce_bool(
                payload.get("normalize_end_tokens"),
                base.normalize_end_tokens,
            ),
            normalize_header_spacing=_coerce_bool(
                payload.get("normalize_header_spacing"),
                base.normalize_header_spacing,
            ),
            normalize_comments=_coerce_bool(
                payload.get("normalize_comments"),
                base.normalize_comments,
            ),
            coalesce_blank_lines=_coerce_bool(
                payload.get("coalesce_blank_lines"),
                base.coalesce_blank_lines,
            ),
        )


def normalize_line_ending(raw: str | None) -> LineEnding:
    """
    Coerce a native `source_line_ending` value to ``"\\r\\n"`` or ``"\\n"``.

    Parameters
    ----------
    raw : str | None
        Native line-ending string returned by `lotm`.

    Returns
    -------
    LineEnding
        ``"\\r\\n"`` if `raw` equals ``"\\r\\n"``, otherwise ``"\\n"``.
    """
    return "\r\n" if raw == "\r\n" else "\n"


def detect_baseline_line_ending(
    raw_bytes: bytes,
    fallback_encoding: str = "utf-8",
) -> LineEnding:
    """
    Detect CRLF vs. LF on raw baseline bytes, sniffing Unicode BOM prefixes first.

    Parameters
    ----------
    raw_bytes : bytes
        Raw document bytes supplied as an updated baseline.
    fallback_encoding : str, default="utf-8"
        Codec used when `raw_bytes` does not carry a Unicode BOM prefix.

    Returns
    -------
    LineEnding
        ``"\\r\\n"`` if CRLF appears in decoded text, otherwise ``"\\n"``.
    """
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    elif raw_bytes.startswith(b"\xff\xfe"):
        encoding = "utf-16-le"
    elif raw_bytes.startswith(b"\xfe\xff"):
        encoding = "utf-16-be"
    else:
        encoding = fallback_encoding.strip() or "utf-8"
    try:
        decoded = raw_bytes.decode(encoding, errors="replace")
    except LookupError:
        decoded = raw_bytes.decode("utf-8", errors="replace")
    return "\r\n" if "\r\n" in decoded else "\n"


__all__ = [
    "DEFAULT_INDENT",
    "FormatPreset",
    "IniFormatOptionsSpec",
    "LineEnding",
    "StrFormatOptionsSpec",
    "detect_baseline_line_ending",
    "normalize_line_ending",
]
