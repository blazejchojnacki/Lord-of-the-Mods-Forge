"""
@file tests/ui/test_editor_dialogs.py
@brief Headless pytest-qt tests for FormatOptionsDialog and ExportStagedPatchDialog.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from lotm_forge.core.format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from lotm_forge.core.pipeline import StagedEntry
from lotm_forge.ui.dialogs import (
    ExportStagedPatchDialog,
    FormatOptionsDialog,
)


def test_format_options_dialog_presets_and_roundtrip(qtbot: QtBot) -> None:
    initial_ini = IniFormatOptionsSpec(
        indent="  ",
        enforce_equals=True,
        normalize_comments=False,
    )
    initial_str = StrFormatOptionsSpec(indent="\t", normalize_end_tokens=True)

    dialog = FormatOptionsDialog(initial_ini, initial_str, initial_tab=1)
    qtbot.addWidget(dialog)

    # Initial state reflects provided specs (custom INI defaults preset to preserve).
    initial_res = dialog.format_options_result()
    assert initial_res.ini_options == initial_ini
    assert initial_res.str_options == initial_str
    assert initial_res.preset == FormatPreset.PRESERVE.value

    # Canonical preset enables all normalization flags on both INI and STR tabs.
    dialog._apply_canonical_preset()
    canon_res = dialog.format_options_result()
    assert canon_res.preset == FormatPreset.CANONICAL.value
    assert canon_res.ini_options == IniFormatOptionsSpec.canonical(indent="  ")
    assert canon_res.str_options == StrFormatOptionsSpec.canonical(indent="\t")

    # Preserve preset clears all normalization flags while retaining chosen indents.
    dialog._apply_preserve_preset()
    pres_res = dialog.format_options_result()
    assert pres_res.preset == FormatPreset.PRESERVE.value
    assert pres_res.ini_options == IniFormatOptionsSpec(indent="  ")
    assert pres_res.str_options == StrFormatOptionsSpec(indent="\t")


def test_export_staged_patch_dialog_validation_unstage_and_modes(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entries = [
        StagedEntry(r"data\ini\unit.ini", b"Object Hero\nEnd\n", "utf-8"),
        StagedEntry(r"data\lotr.str", b'OBJECT:Hero\n  "Hero"\nEND\n', "cp1252"),
    ]
    dialog = ExportStagedPatchDialog(
        "base.big",
        entries,
        default_output_dir=str(tmp_path),
    )
    qtbot.addWidget(dialog)

    # Initially invalid because no output path is entered.
    assert dialog._ok_btn.isEnabled() is False
    assert dialog._error_label.isHidden() is False
    assert len(dialog.staged_entries) == 2

    # Unstage with no row selected is a safe no-op.
    unstaged: list[str] = []
    dialog.entry_unstaged.connect(unstaged.append)
    dialog._table.setCurrentCell(-1, -1)
    dialog._on_unstage_selected()
    assert unstaged == []

    # Unstage second entry updates table and emits virtual path.
    dialog._table.selectRow(1)
    dialog._on_unstage_selected()
    assert unstaged == [r"data\lotr.str"]
    assert len(dialog.staged_entries) == 1

    # Browse dialog forwards DontConfirmOverwrite and fills output line edit.
    chosen_no_ext = tmp_path / "my_patch"
    captured_options: list[object] = []

    def fake_save_dialog(*_args: object, **kwargs: object) -> tuple[str, str]:
        captured_options.append(kwargs.get("options"))
        return str(chosen_no_ext), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake_save_dialog))
    dialog._on_browse_output()
    assert captured_options == [QFileDialog.Option.DontConfirmOverwrite]
    assert dialog._output_edit.text() == str(chosen_no_ext)
    assert dialog._ok_btn.isEnabled() is True

    # Switch to Full Rebuilt Archive and uncheck open-after-export.
    dialog._full_radio.setChecked(True)
    dialog._open_after_cb.setChecked(False)
    dialog._on_accept()

    req = dialog.export_request()
    assert req is not None
    assert req.output_file == tmp_path / "my_patch.big"
    assert req.patch_only is False
    assert req.open_after_export is False


def test_export_staged_patch_dialog_overwrite_confirmation_and_empty_rejection(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing_target = tmp_path / "existing.big"
    existing_target.write_bytes(b"BIGF")
    entry = StagedEntry(r"data\ini\a.ini", b"Object A\nEnd\n", "utf-8")
    dialog = ExportStagedPatchDialog("mod.big", [entry])
    qtbot.addWidget(dialog)

    dialog._output_edit.setText(str(existing_target))
    assert dialog._ok_btn.isEnabled() is True

    # Declining overwrite keeps dialog open and leaves export_request None.
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kw: QMessageBox.StandardButton.No),
    )
    dialog._on_accept()
    assert dialog.export_request() is None

    # Accepting overwrite populates request in delta patch mode.
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kw: QMessageBox.StandardButton.Yes),
    )
    dialog._on_accept()
    req = dialog.export_request()
    assert req is not None
    assert req.output_file == existing_target
    assert req.patch_only is True
    assert req.open_after_export is True

    # Unstaging the final entry disables Export and prevents acceptance.
    dialog2 = ExportStagedPatchDialog("mod.big", [entry])
    qtbot.addWidget(dialog2)
    dialog2._output_edit.setText(str(tmp_path / "out.big"))
    dialog2._table.selectRow(0)
    dialog2._on_unstage_selected()
    assert dialog2.staged_entries == ()
    assert dialog2._ok_btn.isEnabled() is False
    dialog2._on_accept()
    assert dialog2.export_request() is None

    # Dotted filename preserves version suffix when appending .big, and
    # post-suffix existing directory is rejected before prompting.
    dialog3 = ExportStagedPatchDialog("mod.big", [entry])
    qtbot.addWidget(dialog3)
    dotted = tmp_path / "my.mod.v2"
    dialog3._output_edit.setText(str(dotted))
    dialog3._on_accept()
    req3 = dialog3.export_request()
    assert req3 is not None
    assert req3.output_file == tmp_path / "my.mod.v2.big"

    dir_collision = tmp_path / "clash.big"
    dir_collision.mkdir()
    dialog4 = ExportStagedPatchDialog("mod.big", [entry])
    qtbot.addWidget(dialog4)
    dialog4._output_edit.setText(str(tmp_path / "clash"))
    dialog4._on_accept()
    assert dialog4.export_request() is None
    assert dialog4._ok_btn.isEnabled() is False
