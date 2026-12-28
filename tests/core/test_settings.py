"""
@file tests/core/test_settings.py
@brief Unit tests for application paths and atomic JSON settings persistence.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from lotm_forge import APP_SHORT_NAME
from lotm_forge.core.errors import SettingsError
from lotm_forge.core.format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from lotm_forge.core.settings import (
    DEFAULT_PREVIEW_MAX_HEX_BYTES,
    DEFAULT_PREVIEW_MAX_TEXT_BYTES,
    MAX_PREVIEW_MAX_HEX_BYTES,
    MAX_PREVIEW_MAX_TEXT_BYTES,
    MAX_RECENT_FILES,
    MIN_PREVIEW_MAX_HEX_BYTES,
    MIN_PREVIEW_MAX_TEXT_BYTES,
    AppSettings,
    SettingsStore,
    get_app_data_dir,
    get_logs_dir,
)


def test_get_app_data_dir_uses_appdata_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert get_app_data_dir() == tmp_path / APP_SHORT_NAME
    assert get_logs_dir() == tmp_path / APP_SHORT_NAME / "logs"


def test_get_app_data_dir_falls_back_to_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    expected = tmp_path / "AppData" / "Roaming" / APP_SHORT_NAME
    assert get_app_data_dir() == expected
    assert get_logs_dir(tmp_path) == tmp_path / "logs"


def test_recent_files_add_deduplicate_cap_and_remove(tmp_path: Path) -> None:
    settings = AppSettings()
    for idx in range(MAX_RECENT_FILES + 3):
        settings.add_recent_file(tmp_path / f"mod_{idx}.big")

    assert len(settings.recent_files) == MAX_RECENT_FILES
    assert settings.recent_files[0] == str(tmp_path / f"mod_{MAX_RECENT_FILES + 2}.big")

    reopened = tmp_path / f"MOD_{MAX_RECENT_FILES}.BIG"
    settings.add_recent_file(reopened)
    assert len(settings.recent_files) == MAX_RECENT_FILES
    assert settings.recent_files[0] == str(reopened)
    normalized_keys = [os.path.normcase(p) for p in settings.recent_files]
    assert len(set(normalized_keys)) == len(normalized_keys)

    settings.remove_recent_file(tmp_path / f"mod_{MAX_RECENT_FILES}.big")
    assert len(settings.recent_files) == MAX_RECENT_FILES - 1

    settings.remove_recent_file(tmp_path / "nonexistent.big")
    assert len(settings.recent_files) == MAX_RECENT_FILES - 1


def test_recent_overlays_add_deduplicate_cap_and_remove(tmp_path: Path) -> None:
    settings = AppSettings()
    for idx in range(MAX_RECENT_FILES + 2):
        settings.add_recent_overlay(tmp_path / f"game_{idx}")

    assert len(settings.recent_overlays) == MAX_RECENT_FILES
    assert settings.recent_overlays[0] == str(tmp_path / f"game_{MAX_RECENT_FILES + 1}")

    reopened = tmp_path / f"GAME_{MAX_RECENT_FILES}"
    settings.add_recent_overlay(reopened)
    assert len(settings.recent_overlays) == MAX_RECENT_FILES
    assert settings.recent_overlays[0] == str(reopened)
    normalized_keys = [os.path.normcase(p) for p in settings.recent_overlays]
    assert len(set(normalized_keys)) == len(normalized_keys)

    settings.remove_recent_overlay(tmp_path / f"game_{MAX_RECENT_FILES}")
    assert len(settings.recent_overlays) == MAX_RECENT_FILES - 1
    settings.remove_recent_overlay(tmp_path / "nonexistent_dir")
    assert len(settings.recent_overlays) == MAX_RECENT_FILES - 1


def test_recent_config_files_add_deduplicate_cap_and_remove(tmp_path: Path) -> None:
    settings = AppSettings()
    for idx in range(MAX_RECENT_FILES + 2):
        settings.add_recent_config_file(tmp_path / f"cfg_{idx}.ini")

    assert len(settings.recent_config_files) == MAX_RECENT_FILES
    assert settings.recent_config_files[0] == str(
        tmp_path / f"cfg_{MAX_RECENT_FILES + 1}.ini"
    )

    reopened = tmp_path / f"CFG_{MAX_RECENT_FILES}.INI"
    settings.add_recent_config_file(reopened)
    assert len(settings.recent_config_files) == MAX_RECENT_FILES
    assert settings.recent_config_files[0] == str(reopened)

    settings.remove_recent_config_file(tmp_path / f"cfg_{MAX_RECENT_FILES}.ini")
    assert len(settings.recent_config_files) == MAX_RECENT_FILES - 1
    settings.remove_recent_config_file(tmp_path / "absent.str")
    assert len(settings.recent_config_files) == MAX_RECENT_FILES - 1


def test_recent_workspaces_add_deduplicate_cap_and_remove(tmp_path: Path) -> None:
    settings = AppSettings()
    for idx in range(MAX_RECENT_FILES + 2):
        settings.add_recent_workspace(tmp_path / f"ws_{idx}")

    assert len(settings.recent_workspaces) == MAX_RECENT_FILES
    assert settings.recent_workspaces[0] == str(tmp_path / f"ws_{MAX_RECENT_FILES + 1}")

    reopened = tmp_path / f"WS_{MAX_RECENT_FILES}"
    settings.add_recent_workspace(reopened)
    assert len(settings.recent_workspaces) == MAX_RECENT_FILES
    assert settings.recent_workspaces[0] == str(reopened)

    settings.remove_recent_workspace(tmp_path / f"ws_{MAX_RECENT_FILES}")
    assert len(settings.recent_workspaces) == MAX_RECENT_FILES - 1
    settings.remove_recent_workspace(tmp_path / "absent_ws")
    assert len(settings.recent_workspaces) == MAX_RECENT_FILES - 1


def test_settings_store_missing_file_returns_defaults(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    assert store.config_path == tmp_path / "settings.json"
    loaded = store.load()
    assert loaded == AppSettings()
    assert loaded.confirm_exit_with_active_jobs is True
    assert loaded.safe_extraction is True


def test_settings_store_roundtrip_and_no_leftover_temp_files(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "nested" / "settings.json")
    original = AppSettings(
        recent_files=[str(tmp_path / "a.big"), str(tmp_path / "b.big")],
        recent_overlays=[str(tmp_path / "game_a"), str(tmp_path / "game_b")],
        last_open_dir=str(tmp_path),
        last_extract_dir=str(tmp_path / "out"),
        last_pack_source_dir=str(tmp_path / "src"),
        last_pack_output_dir=str(tmp_path / "dist"),
        last_overlay_dir=str(tmp_path / "overlay"),
        last_diff_dir=str(tmp_path / "diff"),
        last_patch_output_dir=str(tmp_path / "patches"),
        theme="light",
        window_geometry_b64="Z2VvbQ==",
        window_state_b64="c3RhdGU=",
        preview_max_text_bytes=65_536,
        preview_max_hex_bytes=1_024,
        confirm_exit_with_active_jobs=False,
        safe_extraction=False,
        recent_config_files=[
            str(tmp_path / "gamedata.ini"),
            str(tmp_path / "lotr.str"),
        ],
        recent_workspaces=[str(tmp_path / "ws_a"), str(tmp_path / "ws_b")],
        last_config_open_dir=str(tmp_path / "ini"),
        last_config_save_dir=str(tmp_path / "out_ini"),
        last_workspace_dir=str(tmp_path / "ws_root"),
        workspace_include_scripts=False,
        workspace_filter_pattern="data\\ini\\*",
        workspace_auto_analyze_on_open=True,
        workspace_lua_dialect="4.0",
        ini_format_preset=FormatPreset.CANONICAL.value,
        ini_format_options=IniFormatOptionsSpec.canonical(indent="\t"),
        str_format_options=StrFormatOptionsSpec.canonical(indent="\t"),
    )

    store.save(original)
    loaded = store.load()

    assert loaded == original
    files_in_dir = [p.name for p in store.config_path.parent.iterdir()]
    assert files_in_dir == ["settings.json"]


@pytest.mark.parametrize("raw_content", ["{invalid json", "[]", '"just a string"'])
def test_settings_store_corrupt_or_non_object_falls_back(
    tmp_path: Path,
    raw_content: str,
) -> None:
    config_path = tmp_path / "settings.json"
    config_path.write_text(raw_content, encoding="utf-8")

    store = SettingsStore(config_path)
    assert store.load() == AppSettings()


def test_settings_store_coerces_invalid_field_values(tmp_path: Path) -> None:
    config_path = tmp_path / "settings.json"
    payload = {
        "recent_files": [
            "C:\\mods\\a.big",
            "c:\\mods\\A.BIG",
            "",
            "   ",
            123,
            *[f"C:\\mods\\m{i}.big" for i in range(MAX_RECENT_FILES + 2)],
        ],
        "recent_overlays": [
            "C:\\game\\mod",
            "c:\\game\\MOD",
            "",
            99,
        ],
        "last_open_dir": 42,
        "last_overlay_dir": None,
        "last_diff_dir": 99,
        "last_patch_output_dir": [],
        "theme": "solarized",
        "preview_max_text_bytes": -10,
        "preview_max_hex_bytes": True,
        "confirm_exit_with_active_jobs": "false",
        "safe_extraction": "no",
        "recent_config_files": [
            "C:\\mods\\a.ini",
            "c:\\mods\\A.INI",
            "",
            123,
            *[f"C:\\mods\\c{i}.ini" for i in range(MAX_RECENT_FILES + 2)],
        ],
        "last_config_open_dir": 11,
        "last_config_save_dir": False,
        "recent_workspaces": [
            "C:\\mods\\ws1",
            "c:\\mods\\WS1",
            "",
            123,
            *[f"C:\\mods\\w{i}" for i in range(MAX_RECENT_FILES + 2)],
        ],
        "last_workspace_dir": 7,
        "workspace_include_scripts": "nope",
        "workspace_filter_pattern": "   ",
        "workspace_auto_analyze_on_open": "yes",
        "workspace_lua_dialect": "99.9-invalid",
        "ini_format_preset": "unknown-preset",
        "ini_format_options": {
            "indent": "invalid-indent",
            "enforce_equals": "yes",
        },
        "str_format_options": "not-a-dict",
    }
    config_path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = SettingsStore(config_path).load()
    assert len(loaded.recent_files) == MAX_RECENT_FILES
    assert loaded.recent_files[0] == "C:\\mods\\a.big"
    assert loaded.recent_overlays == ["C:\\game\\mod"]
    assert len(loaded.recent_config_files) == MAX_RECENT_FILES
    assert loaded.recent_config_files[0] == "C:\\mods\\a.ini"
    assert loaded.last_config_open_dir == ""
    assert loaded.last_config_save_dir == ""
    assert len(loaded.recent_workspaces) == MAX_RECENT_FILES
    assert loaded.recent_workspaces[0] == "C:\\mods\\ws1"
    assert loaded.last_workspace_dir == ""
    assert loaded.workspace_include_scripts is True
    assert loaded.workspace_filter_pattern == "*"
    assert loaded.workspace_auto_analyze_on_open is False
    assert loaded.workspace_lua_dialect == "4.0"
    assert loaded.ini_format_preset == FormatPreset.PRESERVE.value
    assert IniFormatOptionsSpec.from_dict(loaded.ini_format_options) == (
        IniFormatOptionsSpec()
    )
    assert StrFormatOptionsSpec.from_dict(loaded.str_format_options) == (
        StrFormatOptionsSpec()
    )
    assert loaded.last_open_dir == ""
    assert loaded.last_overlay_dir == ""
    assert loaded.last_diff_dir == ""
    assert loaded.last_patch_output_dir == ""
    assert loaded.theme == "dark"
    assert loaded.preview_max_text_bytes == DEFAULT_PREVIEW_MAX_TEXT_BYTES
    assert loaded.preview_max_hex_bytes == DEFAULT_PREVIEW_MAX_HEX_BYTES
    assert loaded.confirm_exit_with_active_jobs is True
    assert loaded.safe_extraction is True


def test_settings_store_clamps_preview_limits_to_bounds(tmp_path: Path) -> None:
    config_path = tmp_path / "settings.json"

    config_path.write_text(
        json.dumps({"preview_max_text_bytes": 1, "preview_max_hex_bytes": 1}),
        encoding="utf-8",
    )
    low = SettingsStore(config_path).load()
    assert low.preview_max_text_bytes == MIN_PREVIEW_MAX_TEXT_BYTES
    assert low.preview_max_hex_bytes == MIN_PREVIEW_MAX_HEX_BYTES

    config_path.write_text(
        json.dumps(
            {
                "preview_max_text_bytes": MAX_PREVIEW_MAX_TEXT_BYTES * 10,
                "preview_max_hex_bytes": MAX_PREVIEW_MAX_HEX_BYTES * 10,
            },
        ),
        encoding="utf-8",
    )
    high = SettingsStore(config_path).load()
    assert high.preview_max_text_bytes == MAX_PREVIEW_MAX_TEXT_BYTES
    assert high.preview_max_hex_bytes == MAX_PREVIEW_MAX_HEX_BYTES


def test_settings_store_non_list_recent_files_returns_empty(tmp_path: Path) -> None:
    config_path = tmp_path / "settings.json"
    config_path.write_text(
        json.dumps({"recent_files": "not-a-list", "recent_overlays": 42}),
        encoding="utf-8",
    )
    loaded = SettingsStore(config_path).load()
    assert loaded.recent_files == []
    assert loaded.recent_overlays == []


def test_settings_store_save_failure_raises_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")

    def fail_replace(_src: object, _dst: object) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(SettingsError) as exc_info:
        store.save(AppSettings())

    assert "simulated replace failure" in exc_info.value.detail
    assert list(tmp_path.iterdir()) == []
