"""
@file tests/ui/test_preferences_dialog.py
@brief pytest-qt unit tests for PreferencesDialog bounds, defaults, and results.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox
from pytestqt.qtbot import QtBot

from lotm_forge.core.settings import (
    DEFAULT_PREVIEW_MAX_HEX_BYTES,
    DEFAULT_PREVIEW_MAX_TEXT_BYTES,
    MAX_PREVIEW_MAX_HEX_BYTES,
    MAX_PREVIEW_MAX_TEXT_BYTES,
    MIN_PREVIEW_MAX_HEX_BYTES,
    MIN_PREVIEW_MAX_TEXT_BYTES,
    AppSettings,
)
from lotm_forge.ui.dialogs import PreferencesDialog, PreferencesResult


def test_preferences_dialog_defaults_bounds_and_result(qtbot: QtBot) -> None:
    dialog = PreferencesDialog(AppSettings())
    qtbot.addWidget(dialog)

    assert dialog.windowTitle() == "Preferences"
    assert dialog.theme_combo.currentData() == "dark"
    assert dialog.text_limit_spin.minimum() == MIN_PREVIEW_MAX_TEXT_BYTES // 1024
    assert dialog.text_limit_spin.maximum() == MAX_PREVIEW_MAX_TEXT_BYTES // 1024
    assert dialog.text_limit_spin.value() == DEFAULT_PREVIEW_MAX_TEXT_BYTES // 1024
    assert dialog.hex_limit_spin.minimum() == MIN_PREVIEW_MAX_HEX_BYTES // 1024
    assert dialog.hex_limit_spin.maximum() == MAX_PREVIEW_MAX_HEX_BYTES // 1024
    assert dialog.hex_limit_spin.value() == DEFAULT_PREVIEW_MAX_HEX_BYTES // 1024
    assert dialog.confirm_exit_checkbox.isChecked() is True
    assert dialog.safe_extraction_checkbox.isChecked() is True
    assert dialog.auto_analyze_checkbox.isChecked() is False

    dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData("light"))
    dialog.text_limit_spin.setValue(256)
    dialog.hex_limit_spin.setValue(8)
    dialog.confirm_exit_checkbox.setChecked(False)
    dialog.safe_extraction_checkbox.setChecked(False)
    dialog.auto_analyze_checkbox.setChecked(True)

    assert dialog.preferences_result() == PreferencesResult(
        theme="light",
        preview_max_text_bytes=256 * 1024,
        preview_max_hex_bytes=8_192,
        confirm_exit_with_active_jobs=False,
        safe_extraction=False,
        workspace_auto_analyze_on_open=True,
    )

    dialog.accept()
    assert dialog.result() == int(QDialog.DialogCode.Accepted)


def test_preferences_dialog_clamps_inputs_and_restores_defaults(
    qtbot: QtBot,
) -> None:
    custom = AppSettings(
        theme="unknown-theme",
        preview_max_text_bytes=MAX_PREVIEW_MAX_TEXT_BYTES * 4,
        preview_max_hex_bytes=1,
        confirm_exit_with_active_jobs=False,
        safe_extraction=False,
        workspace_auto_analyze_on_open=True,
    )
    dialog = PreferencesDialog(custom)
    qtbot.addWidget(dialog)

    assert dialog.theme_combo.currentData() == "dark"
    assert dialog.text_limit_spin.value() == MAX_PREVIEW_MAX_TEXT_BYTES // 1024
    assert dialog.hex_limit_spin.value() == MIN_PREVIEW_MAX_HEX_BYTES // 1024
    assert dialog.confirm_exit_checkbox.isChecked() is False
    assert dialog.safe_extraction_checkbox.isChecked() is False
    assert dialog.auto_analyze_checkbox.isChecked() is True

    # Clicking Cancel button via _on_button_clicked does not reset values.
    cancel_btn = dialog.button_box.button(QDialogButtonBox.StandardButton.Cancel)
    assert cancel_btn is not None
    dialog._on_button_clicked(cancel_btn)
    assert dialog.confirm_exit_checkbox.isChecked() is False

    # Clicking Restore Defaults resets all controls cleanly.
    restore_btn = dialog.button_box.button(
        QDialogButtonBox.StandardButton.RestoreDefaults,
    )
    assert restore_btn is not None
    restore_btn.click()

    assert dialog.preferences_result() == PreferencesResult(
        theme="dark",
        preview_max_text_bytes=DEFAULT_PREVIEW_MAX_TEXT_BYTES,
        preview_max_hex_bytes=DEFAULT_PREVIEW_MAX_HEX_BYTES,
        confirm_exit_with_active_jobs=True,
        safe_extraction=True,
        workspace_auto_analyze_on_open=False,
    )

    # Non-string combo item data falls back safely to "dark".
    dialog.theme_combo.addItem("Custom", 123)
    dialog.theme_combo.setCurrentIndex(dialog.theme_combo.count() - 1)
    assert dialog.preferences_result().theme == "dark"
