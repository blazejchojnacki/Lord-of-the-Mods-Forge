"""
@file tests/ui/test_app.py
@brief pytest-qt unit tests for application theming, icon, DWM styling, and run_app.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

import lotm_forge.app as app_module
from lotm_forge import APP_NAME, APP_SHORT_NAME, __version__
from lotm_forge.app import (
    apply_application_style,
    apply_window_title_bar_theme,
    configure_windows_app_id,
    create_application,
    load_app_icon,
    load_theme_stylesheet,
    run_app,
)
from lotm_forge.core.settings import AppSettings, SettingsStore


def test_configure_windows_app_id_variants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _FakeShell32:
        def SetCurrentProcessExplicitAppUserModelID(self, app_id: str) -> int:
            calls.append(app_id)
            return 0

    monkeypatch.setattr("lotm_forge.app.sys.platform", "linux")
    monkeypatch.setattr(
        "lotm_forge.app.ctypes.windll",
        SimpleNamespace(shell32=_FakeShell32()),
        raising=False,
    )
    configure_windows_app_id("lotm.forge")
    assert calls == []

    monkeypatch.setattr("lotm_forge.app.sys.platform", "win32")
    configure_windows_app_id("lotm.forge")
    assert calls == ["lotm.forge"]

    # Missing windll and OSError are ignored cleanly.
    monkeypatch.setattr("lotm_forge.app.ctypes.windll", None, raising=False)
    configure_windows_app_id("lotm.forge")

    class _FailingShell32:
        def SetCurrentProcessExplicitAppUserModelID(self, _app_id: str) -> int:
            raise OSError("shell32 unavailable")

    monkeypatch.setattr(
        "lotm_forge.app.ctypes.windll",
        SimpleNamespace(shell32=_FailingShell32()),
        raising=False,
    )
    configure_windows_app_id("lotm.forge")


def test_load_app_icon_present_missing_and_error(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    # Existing valid icon file loads into a non-null QIcon.
    icon_dir = tmp_path / "icons"
    icon_dir.mkdir()
    icon_file = icon_dir / "icon.ico"
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.darkYellow)
    assert pixmap.save(str(icon_file), "PNG")

    monkeypatch.setattr("lotm_forge.app.resources.files", lambda _pkg: icon_dir)
    loaded = load_app_icon()
    assert not loaded.isNull()

    # Missing icon file returns a null QIcon cleanly.
    empty_dir = tmp_path / "empty_icons"
    empty_dir.mkdir()
    monkeypatch.setattr("lotm_forge.app.resources.files", lambda _pkg: empty_dir)
    assert load_app_icon().isNull()

    # OSError / ModuleNotFoundError returns a null QIcon cleanly.
    def fail_files(_pkg: str) -> object:
        raise ModuleNotFoundError("no icons pkg")

    monkeypatch.setattr("lotm_forge.app.resources.files", fail_files)
    assert load_app_icon().isNull()


def test_load_theme_stylesheet_dark_light_and_oserror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dark_qss = load_theme_stylesheet("dark")
    light_qss = load_theme_stylesheet("light")
    assert "QMainWindow" in dark_qss
    assert "QTreeView" in dark_qss
    assert load_theme_stylesheet("  DARK ") == dark_qss
    assert "QLabel#welcomeTitleLabel" in light_qss
    assert "QLabel#validationErrorLabel" in light_qss
    for selector in (
        "QFrame#staleIndexBanner",
        "QFrame#duplicateChainPane",
        "QPushButton#problemChipButton",
    ):
        assert selector in dark_qss
        assert selector in light_qss
    assert load_theme_stylesheet("  LIGHT ") == light_qss
    assert load_theme_stylesheet("unknown") == ""

    def fail_resources(_pkg: str) -> object:
        raise OSError("missing theme")

    monkeypatch.setattr("lotm_forge.app.resources.files", fail_resources)
    assert load_theme_stylesheet("dark") == ""
    assert load_theme_stylesheet("light") == ""


def test_apply_application_style_sets_fusion_scheme_and_stylesheet(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    hints = app.styleHints()
    prior_qss = app.styleSheet()
    prior_scheme = hints.colorScheme()
    original_set_scheme = hints.setColorScheme
    recorded_schemes: list[Qt.ColorScheme] = []

    def spy_set_scheme(scheme: Qt.ColorScheme) -> None:
        recorded_schemes.append(scheme)
        original_set_scheme(scheme)

    monkeypatch.setattr(hints, "setColorScheme", spy_set_scheme)
    try:
        apply_application_style(app, "dark")
        assert "QMainWindow" in app.styleSheet()

        apply_application_style(app, "light")
        assert "QLabel#welcomeTitleLabel" in app.styleSheet()
        assert "QMainWindow" not in app.styleSheet()

        assert recorded_schemes == [Qt.ColorScheme.Dark, Qt.ColorScheme.Light]
    finally:
        app.setStyleSheet(prior_qss)
        original_set_scheme(prior_scheme)


def test_apply_window_title_bar_theme_variants(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    widget = QWidget()
    qtbot.addWidget(widget)
    dwm_calls: list[int] = []

    class _FakeDwmapi:
        def DwmSetWindowAttribute(
            self,
            _hwnd: object,
            attr: ctypes.c_uint,
            _value: object,
            _size: object,
        ) -> int:
            dwm_calls.append(attr.value)
            return 0

    # Non-Windows platform is a no-op.
    monkeypatch.setattr("lotm_forge.app.sys.platform", "linux")
    monkeypatch.setattr(
        "lotm_forge.app.ctypes.windll",
        SimpleNamespace(dwmapi=_FakeDwmapi()),
        raising=False,
    )
    apply_window_title_bar_theme(widget, "dark")
    assert dwm_calls == []

    # Windows platform applies dark mode, caption color, and text color.
    monkeypatch.setattr("lotm_forge.app.sys.platform", "win32")
    monkeypatch.setattr(widget, "winId", lambda: 1234)
    apply_window_title_bar_theme(widget, "dark")
    assert dwm_calls == [20, 35, 36]

    dwm_calls.clear()
    apply_window_title_bar_theme(widget, "light")
    assert dwm_calls == [20, 35, 36]

    # Zero HWND and missing windll are skipped cleanly.
    dwm_calls.clear()
    monkeypatch.setattr(widget, "winId", lambda: 0)
    apply_window_title_bar_theme(widget, "dark")
    assert dwm_calls == []

    monkeypatch.setattr(widget, "winId", lambda: 1234)
    monkeypatch.setattr("lotm_forge.app.ctypes.windll", None, raising=False)
    apply_window_title_bar_theme(widget, "dark")

    # DWM OSError is swallowed cleanly.
    class _FailingDwmapi:
        def DwmSetWindowAttribute(self, *_args: object) -> int:
            raise OSError("dwmapi failed")

    monkeypatch.setattr(
        "lotm_forge.app.ctypes.windll",
        SimpleNamespace(dwmapi=_FailingDwmapi()),
        raising=False,
    )
    apply_window_title_bar_theme(widget, "dark")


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
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    events: list[str] = []
    opened_paths: list[Path] = []
    opened_configs: list[Path] = []
    opened_workspaces: list[Path] = []
    opened_overlays: list[Path] = []
    opened_diffs: list[tuple[Path, Path]] = []
    applied_themes: list[str] = []
    title_bar_themes: list[str] = []

    class _StubApp:
        def __init__(self, exit_code: int = 0) -> None:
            self._exit_code = exit_code

        def setWindowIcon(self, _icon: QIcon) -> None:
            events.append("setWindowIcon")

        def exec(self) -> int:
            events.append("exec")
            return self._exit_code

        def processEvents(self) -> None:
            events.append("processEvents")

    class _StubOverlayCtrl:
        def open_overlay_directory(self, folder: Path) -> None:
            opened_overlays.append(folder)

    class _StubDiffCtrl:
        def compare_archives(self, base: Path, target: Path) -> None:
            opened_diffs.append((base, target))

    class _StubWindow:
        def __init__(self, *, settings_store: SettingsStore) -> None:
            self.settings_store = settings_store
            self.overlay_controller = _StubOverlayCtrl()
            self.diff_controller = _StubDiffCtrl()
            events.append(f"window:{settings_store.config_path.name}")

        def show(self) -> None:
            events.append("show")

        def open_archive(self, path: Path) -> None:
            opened_paths.append(path)

        def open_config_file(self, path: Path) -> None:
            opened_configs.append(path)

        def open_workspace_folder(self, folder: Path) -> None:
            opened_workspaces.append(folder)

        def deleteLater(self) -> None:
            events.append("deleteLater")

    stub_app = _StubApp(exit_code=7)
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.darkYellow)
    valid_icon = QIcon(pixmap)

    monkeypatch.setattr(
        app_module,
        "configure_windows_app_id",
        lambda: events.append("appId"),
    )
    monkeypatch.setattr(app_module, "create_application", lambda: stub_app)
    monkeypatch.setattr(
        app_module,
        "apply_application_style",
        lambda _app, theme: applied_themes.append(theme),
    )
    monkeypatch.setattr(app_module, "load_app_icon", lambda: valid_icon)
    monkeypatch.setattr(app_module, "MainWindow", _StubWindow)

    def record_title_bar(_win: object, theme: str) -> None:
        events.append("titleBar")
        title_bar_themes.append(theme)

    monkeypatch.setattr(
        app_module,
        "apply_window_title_bar_theme",
        record_title_bar,
    )
    monkeypatch.setattr(
        "lotm_forge.app.QCoreApplication.sendPostedEvents",
        lambda _obj, _ev: events.append("sendPostedEvents"),
    )

    def immediate_single_shot(_ms: int, callback: Callable[[], object]) -> None:
        events.append("singleShot")
        callback()

    monkeypatch.setattr("lotm_forge.app.QTimer.singleShot", immediate_single_shot)

    store = SettingsStore(tmp_path / "custom_settings.json")
    store.save(AppSettings(theme="light"))

    archives = [
        tmp_path / "a.big",
        tmp_path / "weapon.ini",
        tmp_path / "common.inc",
        tmp_path / "lotr.str",
        tmp_path / "b.big",
    ]
    workspaces = [tmp_path / "my_mod"]
    overlays = [tmp_path / "game_dir"]
    diffs = [(tmp_path / "base.big", tmp_path / "target.big")]
    code = run_app(
        archives,
        initial_workspaces=workspaces,
        initial_overlays=overlays,
        initial_diffs=diffs,
        settings_store=store,
    )

    assert code == 7
    assert applied_themes == ["light"]
    assert title_bar_themes == ["light"]
    assert opened_paths == [tmp_path / "a.big", tmp_path / "b.big"]
    assert opened_configs == [
        tmp_path / "weapon.ini",
        tmp_path / "common.inc",
        tmp_path / "lotr.str",
    ]
    assert opened_workspaces == workspaces
    assert opened_overlays == overlays
    assert opened_diffs == diffs
    assert events == [
        "appId",
        "setWindowIcon",
        "window:custom_settings.json",
        "titleBar",
        "show",
        "singleShot",
        "exec",
        "processEvents",
        "deleteLater",
        "sendPostedEvents",
        "processEvents",
    ]

    # Exercise default settings_store=None, empty archives, and null icon.
    events.clear()
    opened_paths.clear()
    applied_themes.clear()
    title_bar_themes.clear()
    monkeypatch.setattr(app_module, "load_app_icon", QIcon)

    default_code = run_app()
    assert default_code == 7
    assert applied_themes == ["dark"]
    assert title_bar_themes == ["dark"]
    assert opened_paths == []
    assert events == [
        "appId",
        "window:settings.json",
        "titleBar",
        "show",
        "exec",
        "processEvents",
        "deleteLater",
        "sendPostedEvents",
        "processEvents",
    ]
