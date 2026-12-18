"""
@file src/lotm_forge/ui/dialogs/format_options_dialog.py
@brief Modal dialog configuring INI/INC and STR formatting options and presets.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)

_INDENT_CHOICES: tuple[tuple[str, str], ...] = (
    ("4 Spaces", "    "),
    ("2 Spaces", "  "),
    ("Tab (\\t)", "\t"),
)


@dataclass(frozen=True, slots=True)
class FormatOptionsResult:
    """
    Accepted INI and STR formatting specifications from `FormatOptionsDialog`.

    Attributes
    ----------
    preset : str
        Selected preset name (`"preserve"` or `"canonical"`).
    ini_options : IniFormatOptionsSpec
        Configured INI/INC formatting options.
    str_options : StrFormatOptionsSpec
        Configured `.str` formatting options.
    """

    preset: str
    ini_options: IniFormatOptionsSpec
    str_options: StrFormatOptionsSpec


def _set_combo_by_data(combo: QComboBox, value: str) -> None:
    """Select the combo item matching `value`, defaulting to index 0."""
    idx = combo.findData(value)
    combo.setCurrentIndex(idx if idx >= 0 else 0)


class FormatOptionsDialog(QDialog):
    """
    Modal dialog configuring INI/INC and STR formatting rules with preset buttons.

    Parameters
    ----------
    ini_options : IniFormatOptionsSpec
        Current INI/INC formatting specification.
    str_options : StrFormatOptionsSpec
        Current `.str` formatting specification.
    initial_tab : int, default=0
        Initially focused tab (`0` for INI/INC, `1` for STR).
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        ini_options: IniFormatOptionsSpec,
        str_options: StrFormatOptionsSpec,
        *,
        initial_tab: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Format Options")
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        preset_row = QHBoxLayout()
        self._preserve_btn = QPushButton("Preserve Preset", self)
        self._preserve_btn.clicked.connect(self._apply_preserve_preset)
        self._canonical_btn = QPushButton("Canonical Preset", self)
        self._canonical_btn.clicked.connect(self._apply_canonical_preset)
        preset_row.addWidget(self._preserve_btn)
        preset_row.addWidget(self._canonical_btn)
        preset_row.addStretch(1)
        root.addLayout(preset_row)

        self._tabs = QTabWidget(self)
        self._tabs.addTab(self._build_ini_tab(ini_options), "INI / INC")
        self._tabs.addTab(self._build_str_tab(str_options), "STR")
        if 0 <= initial_tab < self._tabs.count():
            self._tabs.setCurrentIndex(initial_tab)
        root.addWidget(self._tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _build_ini_tab(self, options: IniFormatOptionsSpec) -> QWidget:
        """Create the INI/INC formatting options tab panel."""
        page = QWidget(self)
        form = QFormLayout(page)
        self._ini_indent = QComboBox(page)
        for label, val in _INDENT_CHOICES:
            self._ini_indent.addItem(label, val)
        _set_combo_by_data(self._ini_indent, options.indent)

        self._ini_enforce_equals = QCheckBox(
            "Enforce '=' on schema blocks that expect it",
            page,
        )
        self._ini_enforce_equals.setChecked(options.enforce_equals)

        self._ini_norm_end = QCheckBox("Normalize 'End' / 'EndScript' casing", page)
        self._ini_norm_end.setChecked(options.normalize_end_tokens)

        self._ini_norm_header = QCheckBox("Normalize block header spacing", page)
        self._ini_norm_header.setChecked(options.normalize_header_spacing)

        self._ini_norm_stmt = QCheckBox("Normalize 'Key = Value' spacing", page)
        self._ini_norm_stmt.setChecked(options.normalize_statement_equals)

        self._ini_norm_comments = QCheckBox("Normalize comments to ';' prefix", page)
        self._ini_norm_comments.setChecked(options.normalize_comments)

        self._ini_coalesce_blanks = QCheckBox("Coalesce repeated blank lines", page)
        self._ini_coalesce_blanks.setChecked(options.coalesce_blank_lines)

        form.addRow("Indentation:", self._ini_indent)
        form.addRow(self._ini_enforce_equals)
        form.addRow(self._ini_norm_end)
        form.addRow(self._ini_norm_header)
        form.addRow(self._ini_norm_stmt)
        form.addRow(self._ini_norm_comments)
        form.addRow(self._ini_coalesce_blanks)
        return page

    def _build_str_tab(self, options: StrFormatOptionsSpec) -> QWidget:
        """Create the `.str` formatting options tab panel."""
        page = QWidget(self)
        form = QFormLayout(page)
        self._str_indent = QComboBox(page)
        for label, val in _INDENT_CHOICES:
            self._str_indent.addItem(label, val)
        _set_combo_by_data(self._str_indent, options.indent)

        self._str_norm_end = QCheckBox("Normalize 'End' token casing", page)
        self._str_norm_end.setChecked(options.normalize_end_tokens)

        self._str_norm_header = QCheckBox("Normalize entry header spacing", page)
        self._str_norm_header.setChecked(options.normalize_header_spacing)

        self._str_norm_comments = QCheckBox("Normalize comments to ';' prefix", page)
        self._str_norm_comments.setChecked(options.normalize_comments)

        self._str_coalesce_blanks = QCheckBox("Coalesce repeated blank lines", page)
        self._str_coalesce_blanks.setChecked(options.coalesce_blank_lines)

        form.addRow("Indentation:", self._str_indent)
        form.addRow(self._str_norm_end)
        form.addRow(self._str_norm_header)
        form.addRow(self._str_norm_comments)
        form.addRow(self._str_coalesce_blanks)
        return page

    def _apply_preserve_preset(self) -> None:
        """Uncheck all normalization toggles on both tabs."""
        for cb in (
            self._ini_enforce_equals,
            self._ini_norm_end,
            self._ini_norm_header,
            self._ini_norm_stmt,
            self._ini_norm_comments,
            self._ini_coalesce_blanks,
            self._str_norm_end,
            self._str_norm_header,
            self._str_norm_comments,
            self._str_coalesce_blanks,
        ):
            cb.setChecked(False)

    def _apply_canonical_preset(self) -> None:
        """Enable all canonical normalization toggles on both tabs."""
        for cb in (
            self._ini_enforce_equals,
            self._ini_norm_end,
            self._ini_norm_header,
            self._ini_norm_stmt,
            self._ini_norm_comments,
            self._ini_coalesce_blanks,
            self._str_norm_end,
            self._str_norm_header,
            self._str_norm_comments,
            self._str_coalesce_blanks,
        ):
            cb.setChecked(True)

    def format_options_result(self) -> FormatOptionsResult:
        """
        Return the configured `FormatOptionsResult` snapshot.

        Returns
        -------
        FormatOptionsResult
            Selected preset identifier and INI/STR format option records.
        """
        ini_indent = str(self._ini_indent.currentData() or "    ")
        str_indent = str(self._str_indent.currentData() or "    ")
        ini_opts = IniFormatOptionsSpec(
            indent=ini_indent,
            enforce_equals=self._ini_enforce_equals.isChecked(),
            normalize_end_tokens=self._ini_norm_end.isChecked(),
            normalize_header_spacing=self._ini_norm_header.isChecked(),
            normalize_statement_equals=self._ini_norm_stmt.isChecked(),
            normalize_comments=self._ini_norm_comments.isChecked(),
            coalesce_blank_lines=self._ini_coalesce_blanks.isChecked(),
        )
        str_opts = StrFormatOptionsSpec(
            indent=str_indent,
            normalize_end_tokens=self._str_norm_end.isChecked(),
            normalize_header_spacing=self._str_norm_header.isChecked(),
            normalize_comments=self._str_norm_comments.isChecked(),
            coalesce_blank_lines=self._str_coalesce_blanks.isChecked(),
        )
        if ini_opts == IniFormatOptionsSpec(indent=ini_indent):
            preset = FormatPreset.PRESERVE.value
        elif ini_opts == IniFormatOptionsSpec.canonical(indent=ini_indent):
            preset = FormatPreset.CANONICAL.value
        else:
            preset = FormatPreset.PRESERVE.value
        return FormatOptionsResult(
            preset=preset,
            ini_options=ini_opts,
            str_options=str_opts,
        )


__all__ = ["FormatOptionsDialog", "FormatOptionsResult"]
