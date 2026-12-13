"""
@file tests/ui/test_previews.py
@brief pytest-qt unit tests for PreviewRegistry and built-in text/hex viewers.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from lotm_forge.core.session import ArchiveEntryInfo, PreviewPayload
from lotm_forge.ui.views.preview_registry import (
    BasePreviewWidget,
    PreviewRegistration,
    PreviewRegistry,
    normalize_extension,
)
from lotm_forge.ui.views.previews import (
    DEFAULT_TEXT_EXTENSIONS,
    HexPreviewWidget,
    IniPreviewWidget,
    StrPreviewWidget,
    TextPreviewWidget,
    create_default_preview_registry,
    decode_preview_text,
    format_hex_dump,
)


class _DummyPreviewWidget(BasePreviewWidget):
    """Minimal concrete viewer used for PreviewRegistry registration tests."""

    def display_payload(
        self,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
    ) -> None:
        return None

    def clear_preview(self) -> None:
        return None


def _make_reg(
    viewer_id: str,
    extensions: frozenset[str] = frozenset(),
    *,
    priority: int = 0,
    max_bytes: int = 1024,
) -> PreviewRegistration:
    """Create a test PreviewRegistration with a dummy factory."""
    return PreviewRegistration(
        viewer_id=viewer_id,
        display_name=f"{viewer_id} viewer",
        extensions=extensions,
        max_bytes=max_bytes,
        factory=lambda parent: _DummyPreviewWidget(parent),
        priority=priority,
    )


def test_base_preview_widget_abstract_methods(qtbot: QtBot) -> None:
    widget = BasePreviewWidget()
    qtbot.addWidget(widget)
    entry = ArchiveEntryInfo("a.ini", 4, 0)
    payload = PreviewPayload(b"test", 4, False)

    with pytest.raises(NotImplementedError):
        widget.display_payload(entry, payload)
    with pytest.raises(NotImplementedError):
        widget.clear_preview()


@pytest.mark.parametrize(
    ("raw_ext", "expected"),
    [
        ("INI", ".ini"),
        (".INI", ".ini"),
        ("  .w3d  ", ".w3d"),
        ("", ""),
        ("   ", ""),
        (".", ""),
        (" . ", ""),
    ],
)
def test_normalize_extension(raw_ext: str, expected: str) -> None:
    assert normalize_extension(raw_ext) == expected


def test_preview_registration_validation() -> None:
    with pytest.raises(ValueError, match="viewer_id"):
        _make_reg("   ")
    with pytest.raises(ValueError, match="max_bytes"):
        _make_reg("valid", max_bytes=-1)

    zero_cap = _make_reg("zero", max_bytes=0)
    assert zero_cap.max_bytes == 0


def test_preview_registry_priority_replace_unregister_and_fallback() -> None:
    fallback = _make_reg("hex")
    registry = PreviewRegistry(fallback=fallback)
    assert registry.fallback is fallback
    assert registry.resolve("") is fallback
    assert registry.resolve(".") is fallback
    assert registry.resolve(".bin") is fallback

    text_reg = _make_reg("text", frozenset({"ini", "", ".", ".txt"}), priority=0)
    ini_ast_reg = _make_reg("ini_ast", frozenset({".INI"}), priority=10)
    registry.register(text_reg)
    registry.register(ini_ast_reg)

    assert registry.resolve(".ini") is ini_ast_reg
    assert registry.resolve("TXT") is text_reg
    assert {r.viewer_id for r in registry.registered_viewers()} == {
        "hex",
        "text",
        "ini_ast",
    }

    # Re-registering an existing viewer_id replaces its old extension bindings.
    updated_text = _make_reg("text", frozenset({".log"}), priority=0)
    registry.register(updated_text)
    assert registry.resolve(".txt") is fallback
    assert registry.resolve(".log") is updated_text

    # Unregistering high-priority viewer falls back cleanly; remaining stays intact.
    low_ini = _make_reg("low_ini", frozenset({".ini"}), priority=1)
    registry.register(low_ini)
    assert registry.resolve(".ini") is ini_ast_reg
    assert registry.unregister("ini_ast") is True
    assert registry.resolve(".ini") is low_ini
    assert registry.unregister("low_ini") is True
    assert registry.resolve(".ini") is fallback
    assert registry.unregister("unknown") is False

    # Fallback cannot be unregistered directly, but can be swapped via set_fallback.
    with pytest.raises(ValueError, match="fallback"):
        registry.unregister("hex")

    alt_fallback = _make_reg("raw")
    registry.set_fallback(alt_fallback)
    assert registry.fallback is alt_fallback
    assert registry.resolve(".unknown") is alt_fallback


def test_default_preview_registry_wiring(qtbot: QtBot) -> None:
    registry = create_default_preview_registry(max_text_bytes=4096, max_hex_bytes=512)
    text_reg = registry.resolve(".txt")
    ini_reg = registry.resolve(".ini")
    inc_reg = registry.resolve(".inc")
    str_reg = registry.resolve(".str")
    hex_reg = registry.resolve(".w3d")

    assert text_reg.viewer_id == "text"
    assert text_reg.max_bytes == 4096
    assert text_reg.supports_text_diff is True
    assert text_reg.uses_text_limit is True
    assert ini_reg.viewer_id == "ini"
    assert inc_reg.viewer_id == "ini"
    assert ini_reg.priority == 10
    assert ini_reg.supports_text_diff is True
    assert ini_reg.uses_text_limit is True
    assert str_reg.viewer_id == "str"
    assert str_reg.priority == 10
    assert str_reg.supports_text_diff is True
    assert str_reg.uses_text_limit is True
    assert ".str" in DEFAULT_TEXT_EXTENSIONS
    assert hex_reg.viewer_id == "hex"
    assert hex_reg.max_bytes == 512

    parent = QWidget()
    qtbot.addWidget(parent)
    text_widget = text_reg.factory(parent)
    ini_widget = ini_reg.factory(parent)
    str_widget = str_reg.factory(parent)
    hex_widget = hex_reg.factory(parent)
    assert isinstance(text_widget, TextPreviewWidget)
    assert isinstance(ini_widget, IniPreviewWidget)
    assert isinstance(str_widget, StrPreviewWidget)
    assert isinstance(hex_widget, HexPreviewWidget)


def test_decode_preview_text_encoding_fallbacks() -> None:
    text, enc = decode_preview_text(b"\xef\xbb\xbfhello\x00world")
    assert text == "hello\ufffdworld"
    assert enc == "UTF-8 (BOM)"

    utf16_le = "Hi\x00!".encode("utf-16")
    text_le, enc_le = decode_preview_text(utf16_le)
    assert text_le == "Hi\ufffd!"
    assert enc_le == "UTF-16"

    utf16_be = b"\xfe\xff" + "Ok".encode("utf-16-be")
    text_be, enc_be = decode_preview_text(utf16_be)
    assert text_be == "Ok"
    assert enc_be == "UTF-16"

    text_utf8, enc_utf8 = decode_preview_text(b"Damage = 50\x00")
    assert text_utf8 == "Damage = 50\ufffd"
    assert enc_utf8 == "UTF-8"

    # Invalid UTF-8, valid Windows-1252 (e-acute + Euro sign).
    text_cp, enc_cp = decode_preview_text(b"caf\xe9 \x80")
    assert text_cp == "caf\xe9 \u20ac"
    assert enc_cp == "Windows-1252"

    # Invalid UTF-8 and undefined in Windows-1252 (0x81, 0x8D) -> Latin-1 fallback.
    text_l1, enc_l1 = decode_preview_text(b"\x81\x8d\x00")
    assert text_l1 == "\x81\x8d\ufffd"
    assert enc_l1 == "Latin-1"


def test_text_preview_widget_display_truncation_and_clear(qtbot: QtBot) -> None:
    widget = TextPreviewWidget()
    qtbot.addWidget(widget)
    entry = ArchiveEntryInfo("data\\ini\\weapon.ini", 2_048, 0x80)

    widget.display_payload(entry, PreviewPayload(b"Damage = 42", 11, False))
    assert "weapon.ini" in widget.header_text
    assert "UTF-8" in widget.header_text
    assert widget.preview_text == "Damage = 42"
    assert widget.truncation_banner_visible is False

    widget.display_payload(entry, PreviewPayload(b"Damage", 2_048, True))
    assert widget.preview_text == "Damage"
    assert widget.truncation_banner_visible is True

    widget.clear_preview()
    assert widget.header_text == ""
    assert widget.preview_text == ""
    assert widget.truncation_banner_visible is False


def test_format_hex_dump_variants_and_validation() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        format_hex_dump(b"abc", bytes_per_row=0)

    assert format_hex_dump(b"") == "(Empty file — 0 bytes)"
    assert format_hex_dump(b"BIG4", bytes_per_row=4) == "00000000  42 49 47 34  |BIG4|"

    sample = bytes(range(20))
    dump = format_hex_dump(sample, bytes_per_row=16)
    lines = dump.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("00000000  00 01 02 03 04 05 06 07  08 09 0A")
    assert lines[0].endswith("|................|")
    assert lines[1].startswith("00000010  10 11 12 13")
    assert lines[1].endswith("|....|")


def test_hex_preview_widget_display_truncation_and_clear(qtbot: QtBot) -> None:
    widget = HexPreviewWidget()
    qtbot.addWidget(widget)
    entry = ArchiveEntryInfo("data\\art\\hero.w3d", 8_192, 0x120)

    widget.display_payload(entry, PreviewPayload(b"W3D\x00", 4, False))
    assert "hero.w3d" in widget.header_text
    assert "0x00000120" in widget.header_text
    assert "Binary (Hex)" in widget.header_text
    assert "|W3D.|" in widget.preview_text
    assert widget.truncation_banner_visible is False

    widget.display_payload(entry, PreviewPayload(b"W3D\x00", 8_192, True))
    assert widget.truncation_banner_visible is True

    widget.clear_preview()
    assert widget.header_text == ""
    assert widget.preview_text == ""
    assert widget.truncation_banner_visible is False
