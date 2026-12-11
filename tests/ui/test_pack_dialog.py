"""
@file tests/ui/test_pack_dialog.py
@brief pytest-qt tests for PackDirectoryDialog and MainWindow pack workflows.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import ClassVar

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

import lotm_forge.ui.controllers.archive_controller as controller_module
from lotm_forge.core.errors import ArchiveValidationError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
)
from lotm_forge.core.settings import SettingsStore
from lotm_forge.ui.dialogs.pack_dialog import (
    PackDirectoryDialog,
    PackRequest,
    validate_pack_paths,
)
from lotm_forge.ui.main_window import MainWindow
from lotm_forge.workers.job_manager import JobManager


class _FakePackSession:
    """Minimal ExtractableArchiveSession stand-in for auto-open verification."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._closed = False

    @property
    def source_path(self) -> Path:
        return self._path

    @property
    def source_label(self) -> str:
        return self._path.name

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        return [ArchiveEntryInfo("data\\ini\\packed.ini", 24, 64)]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        return PreviewPayload(data=b"packed", total_size=6, truncated=False)

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        return []

    def extract(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
        create_directories: bool = True,
        safe_mode: bool = False,
    ) -> None:
        return None

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        return 0


class _StubPackErrorDialog:
    """Non-blocking QMessageBox stand-in recording pack error dialogs."""

    class Icon:
        Critical = 3

    shown: ClassVar[list[tuple[str, str, str]]] = []

    def __init__(self, _parent: object = None) -> None:
        self._title = ""
        self._text = ""
        self._detail = ""

    def setIcon(self, _icon: object) -> None:
        return None

    def setWindowTitle(self, title: str) -> None:
        self._title = title

    def setText(self, text: str) -> None:
        self._text = text

    def setDetailedText(self, detail: str) -> None:
        self._detail = detail

    def exec(self) -> int:
        _StubPackErrorDialog.shown.append((self._title, self._text, self._detail))
        return 0


def test_validate_pack_paths_covers_all_validation_rules(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert validate_pack_paths("", "out.big") == "Select a source directory to pack."
    assert validate_pack_paths("   ", "out.big") == "Select a source directory to pack."

    missing_src = tmp_path / "does_not_exist"
    assert (
        validate_pack_paths(str(missing_src), str(tmp_path / "out.big"))
        == "Source directory does not exist."
    )

    regular_file = tmp_path / "not_a_dir.txt"
    regular_file.write_text("hi", encoding="utf-8")
    assert (
        validate_pack_paths(str(regular_file), str(tmp_path / "out.big"))
        == "Source directory does not exist."
    )

    src_dir = tmp_path / "mod_src"
    src_dir.mkdir()

    assert (
        validate_pack_paths(str(src_dir), "")
        == "Specify a destination .big archive path."
    )
    assert (
        validate_pack_paths(str(src_dir), "   ")
        == "Specify a destination .big archive path."
    )

    existing_dir = tmp_path / "out_folder"
    existing_dir.mkdir()
    assert (
        validate_pack_paths(str(src_dir), str(existing_dir))
        == "Destination path cannot be an existing directory."
    )

    missing_parent_out = tmp_path / "missing_parent" / "mod.big"
    assert (
        validate_pack_paths(str(src_dir), str(missing_parent_out))
        == "Destination parent directory does not exist."
    )

    nested_out = src_dir / "inside.big"
    assert (
        validate_pack_paths(str(src_dir), str(nested_out))
        == "Destination archive cannot be placed inside the source directory."
    )

    sub_dir = src_dir / "data"
    sub_dir.mkdir()
    assert (
        validate_pack_paths(str(src_dir), str(sub_dir / "deep.big"))
        == "Destination archive cannot be placed inside the source directory."
    )

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("cannot resolve")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", fail_resolve)
        assert (
            validate_pack_paths(str(src_dir), str(tmp_path / "mod.big"))
            == "Unable to resolve source or destination path."
        )

    assert validate_pack_paths(str(src_dir), str(tmp_path / "mod.big")) is None

    existing_file = tmp_path / "overwrite.big"
    existing_file.write_bytes(b"BIG4")
    assert validate_pack_paths(str(src_dir), str(existing_file)) is None


def test_pack_dialog_validation_accept_and_request(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    src_dir = tmp_path / "mod_src"
    src_dir.mkdir()
    out_file = tmp_path / "mod.big"

    dialog = PackDirectoryDialog()
    qtbot.addWidget(dialog)

    assert dialog.pack_button.isEnabled() is False
    assert dialog.validation_message == "Select a source directory to pack."
    assert dialog.open_after_checkbox.isChecked() is True
    assert dialog.pack_request() is None

    # Calling accept() while inputs are invalid keeps the dialog unaccepted.
    dialog.accept()
    assert dialog.result() == 0

    dialog.source_input.setText(str(src_dir))
    assert dialog.pack_button.isEnabled() is False
    assert dialog.validation_message == "Specify a destination .big archive path."

    dialog.output_input.setText(str(out_file))
    dialog.open_after_checkbox.setChecked(False)
    assert dialog.pack_button.isEnabled() is True
    assert dialog.validation_message == ""

    request = dialog.pack_request()
    assert request == PackRequest(
        source_dir=src_dir,
        output_file=out_file,
        open_after_pack=False,
    )

    dialog.accept()
    assert dialog.result() == int(QDialog.DialogCode.Accepted)


def test_pack_dialog_overwrite_confirmation(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    src_dir = tmp_path / "mod_src"
    src_dir.mkdir()
    existing_big = tmp_path / "existing.big"
    existing_big.write_bytes(b"BIG4")

    dialog = PackDirectoryDialog()
    qtbot.addWidget(dialog)
    dialog.source_input.setText(str(src_dir))
    dialog.output_input.setText(str(existing_big))

    prompts: list[tuple[str, str]] = []
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]

    def fake_question(
        _parent: object,
        title: str,
        text: str,
        *_args: object,
    ) -> QMessageBox.StandardButton:
        prompts.append((title, text))
        return answers.pop(0)

    monkeypatch.setattr(
        "lotm_forge.ui.dialogs.pack_dialog.QMessageBox.question",
        fake_question,
    )

    # Declining overwrite keeps the dialog open.
    dialog.accept()
    assert dialog.result() == 0
    assert len(prompts) == 1
    assert prompts[0][0] == "Overwrite Existing Archive"
    assert "existing.big" in prompts[0][1]

    # Confirming overwrite accepts the dialog.
    dialog.accept()
    assert dialog.result() == int(QDialog.DialogCode.Accepted)
    assert len(prompts) == 2


def test_pack_dialog_browse_and_output_path_suggestion(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    initial_src = tmp_path / "initial_mod"
    initial_src.mkdir()
    src_dir = tmp_path / "my_mod"
    src_dir.mkdir()
    out_dir = tmp_path / "builds"
    out_dir.mkdir()
    nested_dir = src_dir / "nested_out"
    nested_dir.mkdir()

    dialog = PackDirectoryDialog(
        initial_source_dir=str(initial_src),
        initial_output_dir=str(out_dir),
        open_after_pack=False,
    )
    qtbot.addWidget(dialog)
    assert dialog.open_after_checkbox.isChecked() is False

    # Cancelled source browse leaves inputs unchanged.
    monkeypatch.setattr(
        "lotm_forge.ui.dialogs.pack_dialog.QFileDialog.getExistingDirectory",
        staticmethod(lambda *_args, **_kwargs: ""),
    )
    dialog._on_browse_source()
    assert dialog.source_input.text() == str(initial_src)
    assert dialog.output_input.text() == ""

    # Output browse uses suggested path and disables duplicate native overwrite prompt.
    save_starts: list[str] = []
    save_options: list[object] = []

    def cancel_save(
        _parent: object,
        _title: str,
        start_path: str,
        _filter: str,
        *,
        options: object = None,
    ) -> tuple[str, str]:
        save_starts.append(start_path)
        save_options.append(options)
        return "", ""

    monkeypatch.setattr(
        "lotm_forge.ui.dialogs.pack_dialog.QFileDialog.getSaveFileName",
        staticmethod(cancel_save),
    )
    dialog._on_browse_output()
    assert save_starts[-1] == str(out_dir / "initial_mod.big")
    assert save_options[-1] == QFileDialog.Option.DontConfirmOverwrite
    assert dialog.output_input.text() == ""

    # Output browse falls back to initial_output_dir when both fields are empty.
    dialog.source_input.clear()
    dialog._on_browse_output()
    assert save_starts[-1] == str(out_dir)

    # Selecting a source directory suggests an output path in initial_output_dir.
    monkeypatch.setattr(
        "lotm_forge.ui.dialogs.pack_dialog.QFileDialog.getExistingDirectory",
        staticmethod(lambda *_args, **_kwargs: str(src_dir)),
    )
    dialog._on_browse_source()
    assert dialog.source_input.text() == str(src_dir)
    assert dialog.output_input.text() == str(out_dir / "my_mod.big")

    # Selecting an output path updates output_input and uses existing text as start.
    custom_out = tmp_path / "custom.big"

    def pick_save(
        _parent: object,
        _title: str,
        start_path: str,
        _filter: str,
        *,
        options: object = None,
    ) -> tuple[str, str]:
        save_starts.append(start_path)
        save_options.append(options)
        return str(custom_out), "BIG Archives (*.big)"

    monkeypatch.setattr(
        "lotm_forge.ui.dialogs.pack_dialog.QFileDialog.getSaveFileName",
        staticmethod(pick_save),
    )
    dialog._on_browse_output()
    assert save_starts[-1] == str(out_dir / "my_mod.big")
    assert save_options[-1] == QFileDialog.Option.DontConfirmOverwrite
    assert dialog.output_input.text() == str(custom_out)

    # Browsing source again does not overwrite a non-empty output_input.
    dialog._on_browse_source()
    assert dialog.output_input.text() == str(custom_out)

    # _suggest_output_path falls back to source_dir.parent when initial_output_dir
    # is inside source_dir, missing, or unresolvable.
    nested_dialog = PackDirectoryDialog(initial_output_dir=str(nested_dir))
    qtbot.addWidget(nested_dialog)
    assert nested_dialog._suggest_output_path(src_dir) == src_dir.parent / "my_mod.big"

    missing_out_dialog = PackDirectoryDialog(
        initial_output_dir=str(tmp_path / "nonexistent_out"),
    )
    qtbot.addWidget(missing_out_dialog)
    assert (
        missing_out_dialog._suggest_output_path(src_dir)
        == src_dir.parent / "my_mod.big"
    )

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("resolve failed")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", fail_resolve)
        assert dialog._suggest_output_path(src_dir) == src_dir.parent / "my_mod.big"

    # Empty source directory name (filesystem root) defaults filename to archive.big.
    root_path = Path(tmp_path.anchor)
    plain_dialog = PackDirectoryDialog()
    qtbot.addWidget(plain_dialog)
    assert plain_dialog._suggest_output_path(root_path).name == "archive.big"


def test_main_window_pack_directory_success_and_auto_open(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    src_dir = tmp_path / "mod_src"
    src_dir.mkdir()
    out_file = tmp_path / "packed.big"
    second_out = tmp_path / "second.big"
    pack_calls: list[tuple[Path, Path]] = []

    def fake_pack(
        source: str | os.PathLike[str],
        output: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        src = Path(source)
        out = Path(output)
        pack_calls.append((src, out))
        if progress_callback is not None:
            progress_callback(ProgressInfo("data\\ini\\packed.ini", 24, 24, 24, 24))
        return out.resolve()

    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=_FakePackSession,
        pack_fn=fake_pack,
    )
    qtbot.addWidget(window)

    dialog_outcomes: list[tuple[int, PackRequest | None]] = [
        (int(QDialog.DialogCode.Rejected), None),
        (
            int(QDialog.DialogCode.Accepted),
            PackRequest(
                source_dir=src_dir,
                output_file=out_file,
                open_after_pack=True,
            ),
        ),
    ]
    dialog_inits: list[tuple[str, str]] = []

    class _StubPackDialog:
        def __init__(
            self,
            *,
            initial_source_dir: str = "",
            initial_output_dir: str = "",
            parent: object = None,
        ) -> None:
            dialog_inits.append((initial_source_dir, initial_output_dir))
            self._code, self._request = dialog_outcomes.pop(0)

        def exec(self) -> int:
            return self._code

        def pack_request(self) -> PackRequest | None:
            return self._request

    monkeypatch.setattr(controller_module, "PackDirectoryDialog", _StubPackDialog)

    try:
        assert window.pack_directory_action.isEnabled() is True

        # Cancelled Pack Directory dialog submits no job.
        window.pack_directory_action.trigger()
        assert pack_calls == []
        assert dialog_inits == [("", "")]

        # Accepted dialog with open_after_pack=True packs and opens the tab.
        window.pack_directory_action.trigger()
        qtbot.waitUntil(
            lambda: window.tab_widget.count() == 1 and not manager.has_active_jobs(),
            timeout=5_000,
        )

        assert pack_calls == [(src_dir, out_file)]
        assert window.settings.last_pack_source_dir == str(src_dir)
        assert window.settings.last_pack_output_dir == str(out_file.parent)
        assert "Packed 'mod_src'" in window.log_text
        assert window.current_tab is not None
        assert window.current_tab.session.source_path == out_file.resolve()

        # Packing with open_after_pack=False does not open a second tab.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.pack_directory(src_dir, second_out, open_after_pack=False)

        assert pack_calls[-1] == (src_dir, second_out)
        assert window.tab_widget.count() == 1
        window.close()
    finally:
        manager.shutdown()


def test_main_window_pack_directory_error_dialog(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubPackErrorDialog.shown.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubPackErrorDialog)

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    src_dir = tmp_path / "bad_src"
    src_dir.mkdir()
    out_file = tmp_path / "bad.big"

    def fail_pack(
        source: str | os.PathLike[str],
        output: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        raise ArchiveValidationError("Case collision detected.", "a.ini vs A.INI")

    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=_FakePackSession,
        pack_fn=fail_pack,
    )
    qtbot.addWidget(window)

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.pack_directory(src_dir, out_file)

        assert _StubPackErrorDialog.shown == [
            ("Pack Directory Failed", "Case collision detected.", "a.ini vs A.INI"),
        ]
        assert "Case collision detected." in window.log_text
        window.close()
    finally:
        manager.shutdown()
