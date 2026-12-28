"""
@file src/lotm_forge/app.py
@brief Qt application bootstrap, theming, icon loading, and MainWindow launcher.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QWidget

from lotm_forge import APP_NAME, APP_SHORT_NAME, __version__
from lotm_forge.core.settings import SettingsStore
from lotm_forge.ui.controllers.editor_controller import EDITABLE_CONFIG_EXTENSIONS
from lotm_forge.ui.main_window import MainWindow

logger = logging.getLogger("lotm_forge.app")

_WINDOWS_APP_USER_MODEL_ID = "lotm.forge"
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36
_DWMWA_COLOR_DEFAULT = 0xFFFFFFFF
_DARK_CAPTION_COLORREF = 0x00302D2B  # #2b2d30 in Win32 COLORREF (0x00BBGGRR)
_DARK_TEXT_COLORREF = 0x00E5E1DF  # #dfe1e5 in Win32 COLORREF (0x00BBGGRR)


def configure_windows_app_id(app_id: str = _WINDOWS_APP_USER_MODEL_ID) -> None:
    """
    Set the Windows AppUserModelID so the taskbar uses the app icon.

    Parameters
    ----------
    app_id : str, default="lotm.forge"
        Explicit Windows application user model identifier.
    """
    if sys.platform != "win32":
        return
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return
    try:
        windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except (AttributeError, OSError) as exc:
        logger.debug("Could not set Windows AppUserModelID: %s", exc)


def load_app_icon() -> QIcon:
    """
    Load the bundled `icon.ico` application icon if present.

    Returns
    -------
    QIcon
        Loaded multi-resolution icon, or a null `QIcon` if unavailable.
    """
    try:
        icon_ref = resources.files("lotm_forge.ui.resources.icons").joinpath(
            "icon.ico",
        )
        with resources.as_file(icon_ref) as icon_path:
            if not icon_path.is_file():
                return QIcon()
            return QIcon(str(icon_path))
    except (ModuleNotFoundError, OSError) as exc:
        logger.warning("Could not load application icon: %s", exc)
        return QIcon()


def load_theme_stylesheet(theme_name: str = "dark") -> str:
    """
    Load a bundled Qt stylesheet by theme name.

    Parameters
    ----------
    theme_name : str, default="dark"
        Theme identifier (e.g., ``"dark"`` or ``"light"``).

    Returns
    -------
    str
        QSS stylesheet text, or ``""`` if the theme name is unknown or unreadable.
    """
    normalized = theme_name.strip().lower()
    if normalized == "dark":
        filename = "dark.qss"
    elif normalized == "light":
        filename = "light.qss"
    else:
        return ""
    try:
        theme_file = resources.files("lotm_forge.ui.resources.themes").joinpath(
            filename,
        )
        return theme_file.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not load theme '%s': %s", normalized, exc)
        return ""


def apply_application_style(app: QApplication, theme: str = "dark") -> None:
    """
    Configure the Qt Fusion style, color scheme, and theme stylesheet.

    Parameters
    ----------
    app : QApplication
        Running Qt application instance.
    theme : str, default="dark"
        Theme name (``"dark"`` or ``"light"``).
    """
    normalized = theme.strip().lower()
    app.setStyle("Fusion")
    color_scheme = Qt.ColorScheme.Dark if normalized == "dark" else Qt.ColorScheme.Light
    app.styleHints().setColorScheme(color_scheme)
    app.setStyleSheet(load_theme_stylesheet(normalized))


def apply_window_title_bar_theme(
    window: QWidget,
    theme: str = "dark",
) -> None:
    """
    Match the native Windows title bar color to the active application theme.

    Parameters
    ----------
    window : QWidget
        Top-level Qt window whose native title bar should be styled.
    theme : str, default="dark"
        Active theme name (``"dark"`` or ``"light"``).
    """
    if sys.platform != "win32":
        return
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return

    hwnd = int(window.winId())
    if hwnd == 0:
        return

    is_dark = theme.strip().lower() == "dark"
    dark_mode = ctypes.c_int(1 if is_dark else 0)
    caption_color = ctypes.c_uint32(
        _DARK_CAPTION_COLORREF if is_dark else _DWMWA_COLOR_DEFAULT,
    )
    text_color = ctypes.c_uint32(
        _DARK_TEXT_COLORREF if is_dark else _DWMWA_COLOR_DEFAULT,
    )

    try:
        dwm_set = windll.dwmapi.DwmSetWindowAttribute
        hwnd_ptr = ctypes.c_void_p(hwnd)
        dwm_set(
            hwnd_ptr,
            ctypes.c_uint(_DWMWA_USE_IMMERSIVE_DARK_MODE),
            ctypes.byref(dark_mode),
            ctypes.c_uint(ctypes.sizeof(dark_mode)),
        )
        dwm_set(
            hwnd_ptr,
            ctypes.c_uint(_DWMWA_CAPTION_COLOR),
            ctypes.byref(caption_color),
            ctypes.c_uint(ctypes.sizeof(caption_color)),
        )
        dwm_set(
            hwnd_ptr,
            ctypes.c_uint(_DWMWA_TEXT_COLOR),
            ctypes.byref(text_color),
            ctypes.c_uint(ctypes.sizeof(text_color)),
        )
    except (AttributeError, OSError) as exc:
        logger.debug("Could not style Windows title bar: %s", exc)


def create_application(argv: Sequence[str] | None = None) -> QApplication:
    """
    Return the active `QApplication`, creating and configuring it if needed.

    Parameters
    ----------
    argv : Sequence[str] | None, default=None
        Optional argument list passed to `QApplication`.

    Returns
    -------
    QApplication
        Configured Qt application instance.
    """
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        app = existing
    else:
        app = QApplication(list(argv) if argv is not None else [])

    app.setApplicationName(APP_SHORT_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    return app


def _open_initial_workspaces(
    window: MainWindow,
    archives: Sequence[Path],
    workspaces: Sequence[Path],
    overlays: Sequence[Path],
    diffs: Sequence[tuple[Path, Path]],
) -> None:
    """Open startup archives, configs, mod workspaces, overlays, and comparisons."""
    for path in archives:
        if path.suffix.lower() in EDITABLE_CONFIG_EXTENSIONS:
            window.open_config_file(path)
        else:
            window.open_archive(path)
    for folder in workspaces:
        window.open_workspace_folder(folder)
    for folder in overlays:
        window.overlay_controller.open_overlay_directory(folder)
    for base_path, target_path in diffs:
        window.diff_controller.compare_archives(base_path, target_path)


def run_app(
    initial_archives: Sequence[Path] = (),
    *,
    initial_workspaces: Sequence[Path] = (),
    initial_overlays: Sequence[Path] = (),
    initial_diffs: Sequence[tuple[Path, Path]] = (),
    settings_store: SettingsStore | None = None,
) -> int:
    """
    Launch the Lord of the Mods Forge desktop window and run the Qt event loop.

    Parameters
    ----------
    initial_archives : Sequence[pathlib.Path], default=()
        Optional `.big` archive paths to open immediately after startup.
    initial_workspaces : Sequence[pathlib.Path], default=()
        Optional mod workspace directories to browse on startup.
    initial_overlays : Sequence[pathlib.Path], default=()
        Optional directories of `.big` archives to mount as overlays on startup.
    initial_diffs : Sequence[tuple[pathlib.Path, pathlib.Path]], default=()
        Optional ``(base, target)`` `.big` pairs to compare on startup.
    settings_store : SettingsStore | None, default=None
        Optional settings persistence store override.

    Returns
    -------
    int
        Qt application exit code.
    """
    configure_windows_app_id()
    app = create_application()
    store = settings_store if settings_store is not None else SettingsStore()
    settings = store.load()
    apply_application_style(app, settings.theme)

    icon = load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    window = MainWindow(settings_store=store)
    apply_window_title_bar_theme(window, settings.theme)
    window.show()

    archives_to_open = list(initial_archives)
    workspaces_to_open = list(initial_workspaces)
    overlays_to_open = list(initial_overlays)
    diffs_to_open = list(initial_diffs)
    if archives_to_open or workspaces_to_open or overlays_to_open or diffs_to_open:
        QTimer.singleShot(
            0,
            lambda: _open_initial_workspaces(
                window,
                archives_to_open,
                workspaces_to_open,
                overlays_to_open,
                diffs_to_open,
            ),
        )

    try:
        return app.exec()
    finally:
        app.processEvents()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
        app.processEvents()


__all__ = [
    "apply_application_style",
    "apply_window_title_bar_theme",
    "configure_windows_app_id",
    "create_application",
    "load_app_icon",
    "load_theme_stylesheet",
    "run_app",
]
