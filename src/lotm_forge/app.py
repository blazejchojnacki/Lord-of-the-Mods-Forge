"""
@file src/lotm_forge/app.py
@brief Qt application bootstrap, Fusion theming, and MainWindow launcher.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication

from lotm_forge import APP_NAME, APP_SHORT_NAME, __version__
from lotm_forge.core.settings import SettingsStore
from lotm_forge.ui.main_window import MainWindow

logger = logging.getLogger("lotm_forge.app")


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
        QSS stylesheet text, or ``""`` when using the default Fusion light palette.
    """
    normalized = theme_name.strip().lower()
    if normalized != "dark":
        return ""
    try:
        theme_file = resources.files("lotm_forge.ui.resources.themes").joinpath(
            "dark.qss",
        )
        return theme_file.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not load theme '%s': %s", normalized, exc)
        return ""


def apply_application_style(app: QApplication, theme: str = "dark") -> None:
    """
    Configure the Qt Fusion style and apply the selected theme stylesheet.

    Parameters
    ----------
    app : QApplication
        Running Qt application instance.
    theme : str, default="dark"
        Theme name (``"dark"`` or ``"light"``).
    """
    app.setStyle("Fusion")
    app.setStyleSheet(load_theme_stylesheet(theme))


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


def run_app(
    initial_archives: Sequence[Path] = (),
    *,
    settings_store: SettingsStore | None = None,
) -> int:
    """
    Launch the Lord of the Mods Forge desktop window and run the Qt event loop.

    Parameters
    ----------
    initial_archives : Sequence[pathlib.Path], default=()
        Optional `.big` archive paths to open immediately after startup.
    settings_store : SettingsStore | None, default=None
        Optional settings persistence store override.

    Returns
    -------
    int
        Qt application exit code.
    """
    app = create_application()
    store = settings_store if settings_store is not None else SettingsStore()
    settings = store.load()
    apply_application_style(app, settings.theme)

    window = MainWindow(settings_store=store)
    window.show()

    archives_to_open = list(initial_archives)
    if archives_to_open:
        QTimer.singleShot(
            0,
            lambda: [window.open_archive(path) for path in archives_to_open],
        )

    try:
        return app.exec()
    finally:
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
        app.processEvents()


__all__ = [
    "apply_application_style",
    "create_application",
    "load_theme_stylesheet",
    "run_app",
]
