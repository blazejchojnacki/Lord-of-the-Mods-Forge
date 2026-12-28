"""
@file src/lotm_forge/ui/dialogs/preferences_dialog.py
@brief Modal Preferences dialog for theme, preview memory caps, and exit safety.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Slot
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.settings import (
    DEFAULT_PREVIEW_MAX_HEX_BYTES,
    DEFAULT_PREVIEW_MAX_TEXT_BYTES,
    MAX_PREVIEW_MAX_HEX_BYTES,
    MAX_PREVIEW_MAX_TEXT_BYTES,
    MIN_PREVIEW_MAX_HEX_BYTES,
    MIN_PREVIEW_MAX_TEXT_BYTES,
    AppSettings,
)
from lotm_forge.ui.models.archive_tree_model import format_byte_size

_BYTES_PER_KIB = 1024


@dataclass(frozen=True, slots=True)
class PreferencesResult:
    """
    Validated user preferences returned by `PreferencesDialog`.

    Attributes
    ----------
    theme : str
        Selected UI theme identifier (``"dark"`` or ``"light"``).
    preview_max_text_bytes : int
        Memory cap in bytes for zero-disk text previews.
    preview_max_hex_bytes : int
        Memory cap in bytes for zero-disk binary hex previews.
    confirm_exit_with_active_jobs : bool
        Whether closing the window prompts when user operations are running.
    safe_extraction : bool, default=True
        Whether directory extractions use transactional safe mode with rollback.
    workspace_auto_analyze_on_open : bool, default=False
        Whether opening a workspace automatically starts indexing/diagnostics.
    """

    theme: str
    preview_max_text_bytes: int
    preview_max_hex_bytes: int
    confirm_exit_with_active_jobs: bool
    safe_extraction: bool = True
    workspace_auto_analyze_on_open: bool = False


def _clamp_kib(num_bytes: int, min_bytes: int, max_bytes: int) -> int:
    """Convert `num_bytes` to KiB clamped within ``[min_bytes, max_bytes]``."""
    min_kib = max(1, min_bytes // _BYTES_PER_KIB)
    max_kib = max(min_kib, max_bytes // _BYTES_PER_KIB)
    raw_kib = round(num_bytes / _BYTES_PER_KIB)
    return max(min_kib, min(max_kib, raw_kib))


class PreferencesDialog(QDialog):
    """
    Modal dialog allowing users to inspect and edit application preferences.

    Parameters
    ----------
    settings : AppSettings
        Current application settings used to populate form controls.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        settings: AppSettings,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(460)

        self._build_ui()
        self._load_values(
            theme=settings.theme,
            preview_max_text_bytes=settings.preview_max_text_bytes,
            preview_max_hex_bytes=settings.preview_max_hex_bytes,
            confirm_exit_with_active_jobs=settings.confirm_exit_with_active_jobs,
            safe_extraction=settings.safe_extraction,
            workspace_auto_analyze_on_open=settings.workspace_auto_analyze_on_open,
        )

    @property
    def theme_combo(self) -> QComboBox:
        """Theme selector combo box."""
        return self._theme_combo

    @property
    def text_limit_spin(self) -> QSpinBox:
        """Text preview memory cap spinbox (in KiB)."""
        return self._text_limit_spin

    @property
    def hex_limit_spin(self) -> QSpinBox:
        """Binary hex preview memory cap spinbox (in KiB)."""
        return self._hex_limit_spin

    @property
    def confirm_exit_checkbox(self) -> QCheckBox:
        """Checkbox controlling active-job exit confirmation."""
        return self._confirm_exit_checkbox

    @property
    def safe_extraction_checkbox(self) -> QCheckBox:
        """Checkbox controlling transactional safe mode for directory extractions."""
        return self._safe_extraction_checkbox

    @property
    def auto_analyze_checkbox(self) -> QCheckBox:
        """Checkbox controlling automatic workspace analysis on open."""
        return self._auto_analyze_checkbox

    @property
    def button_box(self) -> QDialogButtonBox:
        """Dialog button box containing OK, Cancel, and Restore Defaults."""
        return self._button_box

    def preferences_result(self) -> PreferencesResult:
        """
        Return the current dialog values as a `PreferencesResult` snapshot.

        Returns
        -------
        PreferencesResult
            Structured preferences ready to persist and apply live.
        """
        theme_data = self._theme_combo.currentData()
        theme = str(theme_data) if isinstance(theme_data, str) else "dark"
        return PreferencesResult(
            theme=theme,
            preview_max_text_bytes=self._text_limit_spin.value() * _BYTES_PER_KIB,
            preview_max_hex_bytes=self._hex_limit_spin.value() * _BYTES_PER_KIB,
            confirm_exit_with_active_jobs=self._confirm_exit_checkbox.isChecked(),
            safe_extraction=self._safe_extraction_checkbox.isChecked(),
            workspace_auto_analyze_on_open=self._auto_analyze_checkbox.isChecked(),
        )

    def restore_defaults(self) -> None:
        """Reset all dialog controls to their factory default values."""
        self._load_values(
            theme="dark",
            preview_max_text_bytes=DEFAULT_PREVIEW_MAX_TEXT_BYTES,
            preview_max_hex_bytes=DEFAULT_PREVIEW_MAX_HEX_BYTES,
            confirm_exit_with_active_jobs=True,
            safe_extraction=True,
            workspace_auto_analyze_on_open=False,
        )

    def _build_ui(self) -> None:
        """Construct the preferences form, live size hints, and dialog buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)

        self._theme_combo = QComboBox(self)
        self._theme_combo.addItem("Dark", "dark")
        self._theme_combo.addItem("Light", "light")

        min_text_kib = max(1, MIN_PREVIEW_MAX_TEXT_BYTES // _BYTES_PER_KIB)
        max_text_kib = max(min_text_kib, MAX_PREVIEW_MAX_TEXT_BYTES // _BYTES_PER_KIB)
        self._text_limit_spin = QSpinBox(self)
        self._text_limit_spin.setRange(min_text_kib, max_text_kib)
        self._text_limit_spin.setSingleStep(64)
        self._text_limit_spin.setSuffix(" KiB")
        self._text_limit_spin.setToolTip(
            f"Allowed range: {format_byte_size(MIN_PREVIEW_MAX_TEXT_BYTES)} to "
            f"{format_byte_size(MAX_PREVIEW_MAX_TEXT_BYTES)}",
        )
        self._text_limit_spin.valueChanged.connect(self._on_text_limit_changed)

        self._text_limit_hint = QLabel(self)
        text_row = QHBoxLayout()
        text_row.setContentsMargins(0, 0, 0, 0)
        text_row.setSpacing(8)
        text_row.addWidget(self._text_limit_spin, stretch=1)
        text_row.addWidget(self._text_limit_hint)

        min_hex_kib = max(1, MIN_PREVIEW_MAX_HEX_BYTES // _BYTES_PER_KIB)
        max_hex_kib = max(min_hex_kib, MAX_PREVIEW_MAX_HEX_BYTES // _BYTES_PER_KIB)
        self._hex_limit_spin = QSpinBox(self)
        self._hex_limit_spin.setRange(min_hex_kib, max_hex_kib)
        self._hex_limit_spin.setSingleStep(1)
        self._hex_limit_spin.setSuffix(" KiB")
        self._hex_limit_spin.setToolTip(
            f"Allowed range: {format_byte_size(MIN_PREVIEW_MAX_HEX_BYTES)} to "
            f"{format_byte_size(MAX_PREVIEW_MAX_HEX_BYTES)}",
        )
        self._hex_limit_spin.valueChanged.connect(self._on_hex_limit_changed)

        self._hex_limit_hint = QLabel(self)
        hex_row = QHBoxLayout()
        hex_row.setContentsMargins(0, 0, 0, 0)
        hex_row.setSpacing(8)
        hex_row.addWidget(self._hex_limit_spin, stretch=1)
        hex_row.addWidget(self._hex_limit_hint)

        self._confirm_exit_checkbox = QCheckBox(
            "Confirm before exiting while operations are running",
            self,
        )
        self._safe_extraction_checkbox = QCheckBox(
            "Use transactional safe mode for directory extraction "
            "(rollback on cancel or error)",
            self,
        )
        self._auto_analyze_checkbox = QCheckBox(
            "Auto-analyze workspaces on open",
            self,
        )

        form.addRow("Theme:", self._theme_combo)
        form.addRow("Text preview limit:", text_row)
        form.addRow("Hex preview limit:", hex_row)

        self._button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults,
            self,
        )
        self._button_box.accepted.connect(self.accept)
        self._button_box.rejected.connect(self.reject)
        self._button_box.clicked.connect(self._on_button_clicked)

        root_layout.addLayout(form)
        root_layout.addWidget(self._confirm_exit_checkbox)
        root_layout.addWidget(self._safe_extraction_checkbox)
        root_layout.addWidget(self._auto_analyze_checkbox)
        root_layout.addStretch(1)
        root_layout.addWidget(self._button_box)

    def _load_values(
        self,
        *,
        theme: str,
        preview_max_text_bytes: int,
        preview_max_hex_bytes: int,
        confirm_exit_with_active_jobs: bool,
        safe_extraction: bool,
        workspace_auto_analyze_on_open: bool,
    ) -> None:
        """Populate form widgets from explicit preference values."""
        index = self._theme_combo.findData(theme.strip().lower())
        self._theme_combo.setCurrentIndex(index if index >= 0 else 0)

        text_kib = _clamp_kib(
            preview_max_text_bytes,
            MIN_PREVIEW_MAX_TEXT_BYTES,
            MAX_PREVIEW_MAX_TEXT_BYTES,
        )
        self._text_limit_spin.setValue(text_kib)
        self._on_text_limit_changed(text_kib)

        hex_kib = _clamp_kib(
            preview_max_hex_bytes,
            MIN_PREVIEW_MAX_HEX_BYTES,
            MAX_PREVIEW_MAX_HEX_BYTES,
        )
        self._hex_limit_spin.setValue(hex_kib)
        self._on_hex_limit_changed(hex_kib)

        self._confirm_exit_checkbox.setChecked(confirm_exit_with_active_jobs)
        self._safe_extraction_checkbox.setChecked(safe_extraction)
        self._auto_analyze_checkbox.setChecked(workspace_auto_analyze_on_open)

    @Slot(int)
    def _on_text_limit_changed(self, kib_value: int) -> None:
        """Update the human-readable size readout beside the text limit spinbox."""
        self._text_limit_hint.setText(
            f"({format_byte_size(kib_value * _BYTES_PER_KIB)})",
        )

    @Slot(int)
    def _on_hex_limit_changed(self, kib_value: int) -> None:
        """Update the human-readable size readout beside the hex limit spinbox."""
        self._hex_limit_hint.setText(
            f"({format_byte_size(kib_value * _BYTES_PER_KIB)})",
        )

    @Slot(QAbstractButton)
    def _on_button_clicked(self, button: QAbstractButton) -> None:
        """Handle Restore Defaults button clicks without closing the dialog."""
        if (
            self._button_box.standardButton(button)
            == QDialogButtonBox.StandardButton.RestoreDefaults
        ):
            self.restore_defaults()


__all__ = [
    "PreferencesDialog",
    "PreferencesResult",
]
