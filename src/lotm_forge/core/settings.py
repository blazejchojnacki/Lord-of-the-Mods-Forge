"""
@file src/lotm_forge/core/settings.py
@brief Persistent Windows application paths and typed JSON user settings.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from lotm_forge import APP_SHORT_NAME

from .errors import SettingsError
from .format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from .workspace import AVAILABLE_LUA_DIALECTS, DEFAULT_LUA_DIALECT

logger = logging.getLogger("lotm_forge.core.settings")

MAX_RECENT_FILES = 10
MIN_PREVIEW_MAX_TEXT_BYTES = 4_096  # 4 KiB
DEFAULT_PREVIEW_MAX_TEXT_BYTES = 1_048_576  # 1 MiB
MAX_PREVIEW_MAX_TEXT_BYTES = 33_554_432  # 32 MiB
MIN_PREVIEW_MAX_HEX_BYTES = 1_024  # 1 KiB
DEFAULT_PREVIEW_MAX_HEX_BYTES = 4_096  # 4 KiB
MAX_PREVIEW_MAX_HEX_BYTES = 1_048_576  # 1 MiB
_VALID_THEMES = frozenset({"dark", "light"})
_VALID_PRESETS = frozenset({FormatPreset.PRESERVE.value, FormatPreset.CANONICAL.value})
_VALID_LUA_DIALECTS = frozenset(version for version, _label in AVAILABLE_LUA_DIALECTS)


def get_app_data_dir() -> Path:
    """
    Resolve the per-user application data directory for Lord of the Mods Forge.

    Returns
    -------
    pathlib.Path
        Directory under ``%APPDATA%\\lotm-forge`` on Windows, or a user-home
        fallback when ``APPDATA`` is not defined.

    Examples
    --------
    >>> get_app_data_dir().name
    'lotm-forge'
    """
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_SHORT_NAME
    return Path.home() / "AppData" / "Roaming" / APP_SHORT_NAME


def get_logs_dir(app_data_dir: Path | None = None) -> Path:
    """
    Resolve the directory used for runtime and crash log files.

    Parameters
    ----------
    app_data_dir : pathlib.Path | None, default=None
        Optional base application data directory override.

    Returns
    -------
    pathlib.Path
        Path to the ``logs`` subdirectory.
    """
    base = app_data_dir if app_data_dir is not None else get_app_data_dir()
    return base / "logs"


@dataclass(slots=True)
class AppSettings:
    """
    Typed user configuration persisted between sessions.

    Attributes
    ----------
    recent_files : list[str]
        Recently opened archive paths ordered from most to least recent.
    recent_overlays : list[str]
        Recently opened overlay directory paths ordered from most to least recent.
    recent_config_files : list[str]
        Recently opened `.ini`/`.inc`/`.str` config paths ordered most-recent first.
    recent_workspaces : list[str]
        Recently opened mod workspace directories ordered most-recent first.
    last_open_dir : str
        Last directory used in the Open Archive dialog.
    last_extract_dir : str
        Last destination directory used for extraction.
    last_pack_source_dir : str
        Last source directory chosen in Pack Directory.
    last_pack_output_dir : str
        Last output directory chosen for packed ``.big`` archives.
    last_overlay_dir : str
        Last directory chosen when opening a `BigOverlay` workspace.
    last_diff_dir : str
        Last directory chosen when picking archives for `BigDiff` comparison.
    last_patch_output_dir : str
        Last output directory chosen when exporting a delta patch ``.big``.
    last_config_open_dir : str
        Last directory used when opening a standalone `.ini`/`.inc`/`.str` file.
    last_config_save_dir : str
        Last directory used when saving or copying a config file.
    last_workspace_dir : str
        Last directory chosen when opening a mod workspace folder.
    workspace_include_scripts : bool
        Whether workspace diagnostics scan embedded and standalone Lua scripts.
    workspace_filter_pattern : str
        Default glob pattern restricting workspace indexing and analysis.
    workspace_auto_analyze_on_open : bool
        Whether newly opened workspaces start indexing automatically.
    workspace_lua_dialect : str
        Lua dialect version string used by workspace indexing and diagnostics.
    ini_format_preset : str
        Active INI/INC format preset identifier (``"preserve"`` or ``"canonical"``).
    ini_format_options : IniFormatOptionsSpec
        Persisted INI/INC formatting options.
    str_format_options : StrFormatOptionsSpec
        Persisted `.str` localization formatting options.
    theme : str
        UI theme identifier (``"dark"`` or ``"light"``).
    window_geometry_b64 : str
        Base64-encoded main window geometry snapshot.
    window_state_b64 : str
        Base64-encoded main window dock and toolbar state snapshot.
    preview_max_text_bytes : int
        Maximum byte slice loaded into memory for text previews.
    preview_max_hex_bytes : int
        Maximum byte slice loaded into memory for binary hex previews.
    confirm_exit_with_active_jobs : bool
        Prompt for confirmation before exiting while user operations are running.
    safe_extraction : bool
        Use transactional safe mode (staging + rollback on error/cancel) for
        directory extractions.
    """

    recent_files: list[str] = field(default_factory=list)
    recent_overlays: list[str] = field(default_factory=list)
    recent_config_files: list[str] = field(default_factory=list)
    recent_workspaces: list[str] = field(default_factory=list)
    last_open_dir: str = ""
    last_extract_dir: str = ""
    last_pack_source_dir: str = ""
    last_pack_output_dir: str = ""
    last_overlay_dir: str = ""
    last_diff_dir: str = ""
    last_patch_output_dir: str = ""
    last_config_open_dir: str = ""
    last_config_save_dir: str = ""
    last_workspace_dir: str = ""
    workspace_include_scripts: bool = True
    workspace_filter_pattern: str = "*"
    workspace_auto_analyze_on_open: bool = False
    workspace_lua_dialect: str = DEFAULT_LUA_DIALECT
    ini_format_preset: str = FormatPreset.PRESERVE.value
    ini_format_options: IniFormatOptionsSpec = field(
        default_factory=IniFormatOptionsSpec,
    )
    str_format_options: StrFormatOptionsSpec = field(
        default_factory=StrFormatOptionsSpec,
    )
    theme: str = "dark"
    window_geometry_b64: str = ""
    window_state_b64: str = ""
    preview_max_text_bytes: int = DEFAULT_PREVIEW_MAX_TEXT_BYTES
    preview_max_hex_bytes: int = DEFAULT_PREVIEW_MAX_HEX_BYTES
    confirm_exit_with_active_jobs: bool = True
    safe_extraction: bool = True

    def add_recent_file(self, file_path: str | os.PathLike[str]) -> None:
        """
        Insert a file path at the front of the recent-files list.

        Deduplicates existing entries using platform path case normalization and
        caps the list length at `MAX_RECENT_FILES`.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to the archive file that was opened.
        """
        normalized = str(Path(file_path))
        key = os.path.normcase(normalized)
        filtered = [p for p in self.recent_files if os.path.normcase(p) != key]
        self.recent_files = [normalized, *filtered][:MAX_RECENT_FILES]

    def remove_recent_file(self, file_path: str | os.PathLike[str]) -> None:
        """
        Remove a path from the recent-files list if present.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to remove from the list.
        """
        key = os.path.normcase(str(Path(file_path)))
        self.recent_files = [p for p in self.recent_files if os.path.normcase(p) != key]

    def add_recent_overlay(self, dir_path: str | os.PathLike[str]) -> None:
        """
        Insert an overlay directory path at the front of the recent-overlays list.

        Deduplicates existing entries using platform path case normalization and
        caps the list length at `MAX_RECENT_FILES`.

        Parameters
        ----------
        dir_path : str | os.PathLike[str]
            Path to the overlay directory that was mounted.
        """
        normalized = str(Path(dir_path))
        key = os.path.normcase(normalized)
        filtered = [p for p in self.recent_overlays if os.path.normcase(p) != key]
        self.recent_overlays = [normalized, *filtered][:MAX_RECENT_FILES]

    def remove_recent_overlay(self, dir_path: str | os.PathLike[str]) -> None:
        """
        Remove a directory path from the recent-overlays list if present.

        Parameters
        ----------
        dir_path : str | os.PathLike[str]
            Directory path to remove from the list.
        """
        key = os.path.normcase(str(Path(dir_path)))
        self.recent_overlays = [
            p for p in self.recent_overlays if os.path.normcase(p) != key
        ]

    def add_recent_config_file(self, file_path: str | os.PathLike[str]) -> None:
        """
        Insert a config file path at the front of `recent_config_files`.

        Deduplicates case-insensitively and caps at `MAX_RECENT_FILES`.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to the `.ini`, `.inc`, or `.str` file that was opened.
        """
        normalized = str(Path(file_path))
        key = os.path.normcase(normalized)
        filtered = [p for p in self.recent_config_files if os.path.normcase(p) != key]
        self.recent_config_files = [normalized, *filtered][:MAX_RECENT_FILES]

    def remove_recent_config_file(self, file_path: str | os.PathLike[str]) -> None:
        """
        Remove a path from `recent_config_files` if present.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Config file path to remove from the list.
        """
        key = os.path.normcase(str(Path(file_path)))
        self.recent_config_files = [
            p for p in self.recent_config_files if os.path.normcase(p) != key
        ]

    def add_recent_workspace(self, dir_path: str | os.PathLike[str]) -> None:
        """
        Insert a workspace directory path at the front of `recent_workspaces`.

        Deduplicates case-insensitively and caps at `MAX_RECENT_FILES`.

        Parameters
        ----------
        dir_path : str | os.PathLike[str]
            Path to the mod workspace directory that was opened.
        """
        normalized = str(Path(dir_path))
        key = os.path.normcase(normalized)
        filtered = [p for p in self.recent_workspaces if os.path.normcase(p) != key]
        self.recent_workspaces = [normalized, *filtered][:MAX_RECENT_FILES]

    def remove_recent_workspace(self, dir_path: str | os.PathLike[str]) -> None:
        """
        Remove a directory path from `recent_workspaces` if present.

        Parameters
        ----------
        dir_path : str | os.PathLike[str]
            Workspace directory path to remove from the list.
        """
        key = os.path.normcase(str(Path(dir_path)))
        self.recent_workspaces = [
            p for p in self.recent_workspaces if os.path.normcase(p) != key
        ]


def _coerce_str(payload: dict[str, object], key: str, default: str) -> str:
    """Return a string field from a decoded JSON object or fall back to default."""
    value = payload.get(key)
    return value if isinstance(value, str) else default


def _coerce_bool(payload: dict[str, object], key: str, default: bool) -> bool:
    """Return a boolean field from a decoded JSON object or fall back to default."""
    value = payload.get(key)
    return value if isinstance(value, bool) else default


def _coerce_bounded_positive_int(
    payload: dict[str, object],
    key: str,
    default: int,
    *,
    min_value: int,
    max_value: int,
) -> int:
    """Return a positive integer clamped to [min_value, max_value] or default."""
    value = payload.get(key)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return max(min_value, min(max_value, value))
    return default


def _coerce_recent_paths(payload: dict[str, object], key: str) -> list[str]:
    """Validate, deduplicate, and cap a recent-paths list from JSON."""
    raw = payload.get(key)
    if not isinstance(raw, list):
        return []

    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            continue
        norm_key = os.path.normcase(item)
        if norm_key not in seen:
            seen.add(norm_key)
            result.append(item)
            if len(result) >= MAX_RECENT_FILES:
                break
    return result


class SettingsStore:
    """
    Atomic JSON persistence store for `AppSettings`.

    Parameters
    ----------
    config_path : pathlib.Path | None, default=None
        Explicit path to ``settings.json``. When ``None``, defaults to
        ``get_app_data_dir() / "settings.json"``.
    """

    def __init__(self, config_path: Path | None = None) -> None:
        self._config_path = (
            config_path
            if config_path is not None
            else get_app_data_dir() / "settings.json"
        )

    @property
    def config_path(self) -> Path:
        """Path to the backing JSON configuration file."""
        return self._config_path

    def load(self) -> AppSettings:
        """
        Load settings from disk, falling back to defaults if missing or corrupt.

        Returns
        -------
        AppSettings
            Validated settings instance.
        """
        if not self._config_path.is_file():
            return AppSettings()

        try:
            raw_text = self._config_path.read_text(encoding="utf-8")
            decoded: object = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "Could not load settings from %s (%s); using defaults.",
                self._config_path,
                exc,
            )
            return AppSettings()

        if not isinstance(decoded, dict):
            logger.warning(
                "Settings file %s did not contain a JSON object; using defaults.",
                self._config_path,
            )
            return AppSettings()

        payload: dict[str, object] = {str(k): v for k, v in decoded.items()}
        theme = _coerce_str(payload, "theme", "dark")
        if theme not in _VALID_THEMES:
            theme = "dark"
        ini_preset = _coerce_str(
            payload,
            "ini_format_preset",
            FormatPreset.PRESERVE.value,
        )
        if ini_preset not in _VALID_PRESETS:
            ini_preset = FormatPreset.PRESERVE.value
        ws_filter = _coerce_str(payload, "workspace_filter_pattern", "*").strip()
        if not ws_filter:
            ws_filter = "*"
        ws_lua_dialect = _coerce_str(
            payload,
            "workspace_lua_dialect",
            DEFAULT_LUA_DIALECT,
        ).strip()
        if ws_lua_dialect not in _VALID_LUA_DIALECTS:
            ws_lua_dialect = DEFAULT_LUA_DIALECT

        return AppSettings(
            recent_files=_coerce_recent_paths(payload, "recent_files"),
            recent_overlays=_coerce_recent_paths(payload, "recent_overlays"),
            recent_config_files=_coerce_recent_paths(payload, "recent_config_files"),
            recent_workspaces=_coerce_recent_paths(payload, "recent_workspaces"),
            last_open_dir=_coerce_str(payload, "last_open_dir", ""),
            last_extract_dir=_coerce_str(payload, "last_extract_dir", ""),
            last_pack_source_dir=_coerce_str(payload, "last_pack_source_dir", ""),
            last_pack_output_dir=_coerce_str(payload, "last_pack_output_dir", ""),
            last_overlay_dir=_coerce_str(payload, "last_overlay_dir", ""),
            last_diff_dir=_coerce_str(payload, "last_diff_dir", ""),
            last_patch_output_dir=_coerce_str(payload, "last_patch_output_dir", ""),
            last_config_open_dir=_coerce_str(payload, "last_config_open_dir", ""),
            last_config_save_dir=_coerce_str(payload, "last_config_save_dir", ""),
            last_workspace_dir=_coerce_str(payload, "last_workspace_dir", ""),
            workspace_include_scripts=_coerce_bool(
                payload,
                "workspace_include_scripts",
                True,
            ),
            workspace_filter_pattern=ws_filter,
            workspace_auto_analyze_on_open=_coerce_bool(
                payload,
                "workspace_auto_analyze_on_open",
                False,
            ),
            workspace_lua_dialect=ws_lua_dialect,
            ini_format_preset=ini_preset,
            ini_format_options=IniFormatOptionsSpec.from_dict(
                payload.get("ini_format_options"),
            ),
            str_format_options=StrFormatOptionsSpec.from_dict(
                payload.get("str_format_options"),
            ),
            theme=theme,
            window_geometry_b64=_coerce_str(payload, "window_geometry_b64", ""),
            window_state_b64=_coerce_str(payload, "window_state_b64", ""),
            preview_max_text_bytes=_coerce_bounded_positive_int(
                payload,
                "preview_max_text_bytes",
                DEFAULT_PREVIEW_MAX_TEXT_BYTES,
                min_value=MIN_PREVIEW_MAX_TEXT_BYTES,
                max_value=MAX_PREVIEW_MAX_TEXT_BYTES,
            ),
            preview_max_hex_bytes=_coerce_bounded_positive_int(
                payload,
                "preview_max_hex_bytes",
                DEFAULT_PREVIEW_MAX_HEX_BYTES,
                min_value=MIN_PREVIEW_MAX_HEX_BYTES,
                max_value=MAX_PREVIEW_MAX_HEX_BYTES,
            ),
            confirm_exit_with_active_jobs=_coerce_bool(
                payload,
                "confirm_exit_with_active_jobs",
                True,
            ),
            safe_extraction=_coerce_bool(
                payload,
                "safe_extraction",
                True,
            ),
        )

    def save(self, settings: AppSettings) -> None:
        """
        Atomically persist `settings` to disk as UTF-8 JSON.

        Parameters
        ----------
        settings : AppSettings
            Settings state to write.

        Raises
        ------
        SettingsError
            If the configuration directory cannot be created or written.
        """
        serialized = json.dumps(asdict(settings), indent=2, ensure_ascii=False) + "\n"
        temp_path: Path | None = None
        try:
            self._config_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._config_path.parent,
                prefix=f".{self._config_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                temp_path = Path(tmp_file.name)
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(temp_path, self._config_path)
        except OSError as exc:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    logger.debug(
                        "Failed to remove temporary settings file %s",
                        temp_path,
                    )
            raise SettingsError(
                f"Failed to save settings to '{self._config_path}'.",
                str(exc),
            ) from exc


__all__ = [
    "DEFAULT_PREVIEW_MAX_HEX_BYTES",
    "DEFAULT_PREVIEW_MAX_TEXT_BYTES",
    "MAX_PREVIEW_MAX_HEX_BYTES",
    "MAX_PREVIEW_MAX_TEXT_BYTES",
    "MAX_RECENT_FILES",
    "MIN_PREVIEW_MAX_HEX_BYTES",
    "MIN_PREVIEW_MAX_TEXT_BYTES",
    "AppSettings",
    "SettingsStore",
    "get_app_data_dir",
    "get_logs_dir",
]
