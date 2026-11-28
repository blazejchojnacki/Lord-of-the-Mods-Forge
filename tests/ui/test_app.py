"""
@file tests/ui/test_app.py
@brief pytest-qt unit tests for application theming, bootstrap, and run_app.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

import lotm_forge.app as app_module
from lotm_forge import APP_NAME, APP_SHORT_NAME, __version__
from lotm_forge.app import (
    apply_application_style,
    create_application,
    load_theme_stylesheet,
    run_app,
)
from lotm_forge.core.settings import AppSettings, SettingsStore


def test_load_theme_stylesheet_dark_light_and_oserror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dark_qss = load_theme_stylesheet("dark")
    assert "QMainWindow" in dark_qss
    assert "QTreeView" in dark_qss
    assert load_theme_stylesheet("  DARK ") == dark_qss
    assert load_theme_stylesheet("light") == ""

    def fail_resources(_pkg: str) -> object:
        raise OSError("missing theme")

    monkeypatch.setattr(app_module.resources, "files", fail_resources)
    assert load_theme_stylesheet("dark") == ""


def test_apply_application_style_sets_fusion_and_stylesheet(qtbot: QtBot) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    prior_qss = app.styleSheet()
    try:
        apply_application_style(app, "dark")
        assert "QMainWindow" in app.styleSheet()

        apply_application_style(app, "light")
        assert app.styleSheet() == ""
    finally:
        app.setStyleSheet(prior_qss)


def test_create_application_reuses_and_creates_instance(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    existing = create_application()
    assert existing is QApplication.instance()
    assert existing.applicationName() == APP_SHORT_NAME
    assert existing.applicationDisplayName() == APP_NAME
    assert existing.applicationVersion() == __version__

    created_args: list[list[str]] = []

    class _StubQApplication:
        def __init__(self, argv: list[str]) -> None:
            created_args.append(argv)
            self.name = ""
            self.display_name = ""
            self.version = ""

        @staticmethod
        def instance() -> None:
            return None

        def setApplicationName(self, name: str) -> None:
            self.name = name

        def setApplicationDisplayName(self, name: str) -> None:
            self.display_name = name

        def setApplicationVersion(self, version: str) -> None:
            self.version = version

    monkeypatch.setattr(app_module, "QApplication", _StubQApplication)

    stub_default = create_application()
    assert isinstance(stub_default, _StubQApplication)
    assert stub_default.name == APP_SHORT_NAME
    assert stub_default.display_name == APP_NAME
    assert stub_default.version == __version__

    create_application(["lotm-forge", "--debug"])
    assert created_args == [[], ["lotm-forge", "--debug"]]


def test_run_app_launches_window_opens_archives_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    events: list[str] = []
    opened_paths: list[Path] = []
    applied_themes: list[str] = []

    class _StubApp:
        def __init__(self, exit_code: int = 0) -> None:
            self._exit_code = exit_code

        def exec(self) -> int:
            events.append("exec")
            return self._exit_code

        def processEvents(self) -> None:
            events.append("processEvents")

    class _StubWindow:
        def __init__(self, *, settings_store: SettingsStore) -> None:
            self.settings_store = settings_store
            events.append(f"window:{settings_store.config_path.name}")

        def show(self) -> None:
            events.append("show")

        def open_archive(self, path: Path) -> None:
            opened_paths.append(path)

        def deleteLater(self) -> None:
            events.append("deleteLater")

    stub_app = _StubApp(exit_code=7)
    monkeypatch.setattr(app_module, "create_application", lambda: stub_app)
    monkeypatch.setattr(
        app_module,
        "apply_application_style",
        lambda _app, theme: applied_themes.append(theme),
    )
    monkeypatch.setattr(app_module, "MainWindow", _StubWindow)
    monkeypatch.setattr(
        app_module.QCoreApplication,
        "sendPostedEvents",
        lambda _obj, _ev: events.append("sendPostedEvents"),
    )

    def immediate_single_shot(_ms: int, callback: Callable[[], object]) -> None:
        events.append("singleShot")
        callback()

    monkeypatch.setattr(app_module.QTimer, "singleShot", immediate_single_shot)

    store = SettingsStore(tmp_path / "custom_settings.json")
    store.save(AppSettings(theme="light"))

    archives = [tmp_path / "a.big", tmp_path / "b.big"]
    code = run_app(archives, settings_store=store)

    assert code == 7
    assert applied_themes == ["light"]
    assert opened_paths == archives
    assert events == [
        "window:custom_settings.json",
        "show",
        "singleShot",
        "exec",
        "deleteLater",
        "sendPostedEvents",
        "processEvents",
    ]

    # Exercise default settings_store=None and empty initial_archives.
    events.clear()
    opened_paths.clear()
    applied_themes.clear()
    default_code = run_app()
    assert default_code == 7
    assert applied_themes == ["dark"]
    assert opened_paths == []
    assert events == [
        "window:settings.json",
        "show",
        "exec",
        "deleteLater",
        "sendPostedEvents",
        "processEvents",
    ]
