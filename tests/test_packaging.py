"""
@file tests/test_packaging.py
@brief Unit tests for the Windows Nuitka standalone packaging script.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import io
import os
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from lotm_forge import APP_NAME, APP_SHORT_NAME, __version__, _resolve_version

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "packaging" / "build_nuitka.py"
_MODULE_NAME = "_lotm_forge_build_nuitka"


def _load_build_nuitka() -> ModuleType:
    """Load packaging/build_nuitka.py directly without colliding with PyPA packaging."""
    existing = sys.modules.get(_MODULE_NAME)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


build_nuitka: Any = _load_build_nuitka()


@pytest.mark.parametrize(
    ("raw_version", "expected"),
    [
        ("0.1.0", "0.1.0.0"),
        ("1.2.3.4", "1.2.3.4"),
        ("2", "2.0.0.0"),
        ("0.2.0rc1", "0.2.0.0"),
        ("  3.4.5.post1  ", "3.4.5.0"),
    ],
)
def test_parse_numeric_version_valid(raw_version: str, expected: str) -> None:
    assert build_nuitka.parse_numeric_version(raw_version) == expected


@pytest.mark.parametrize("bad_version", ["", "   ", "abc", "v0.1.0"])
def test_parse_numeric_version_invalid(bad_version: str) -> None:
    with pytest.raises(ValueError, match="numeric release"):
        build_nuitka.parse_numeric_version(bad_version)


def test_verify_environment_passes_and_reports_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    entry = tmp_path / "entry_point.py"
    entry.write_text("print('ok')\n", encoding="utf-8")
    icon = tmp_path / "forge.ico"
    icon.write_bytes(b"\x00\x00\x01\x00")

    monkeypatch.setattr(
        build_nuitka.importlib.util,
        "find_spec",
        lambda _name: object(),
    )
    ok_cfg = build_nuitka.BuildConfig(
        entry_point=entry,
        output_dir=tmp_path / "out",
        icon_path=icon,
        jobs=4,
    )
    assert build_nuitka.verify_environment(ok_cfg) == []

    # Missing entry point, missing icon, invalid jobs, and missing modules.
    monkeypatch.setattr(
        build_nuitka.importlib.util,
        "find_spec",
        lambda name: None if name in {"nuitka", "lotm"} else object(),
    )
    bad_cfg = build_nuitka.BuildConfig(
        entry_point=tmp_path / "missing_entry.py",
        output_dir=tmp_path / "out",
        icon_path=tmp_path / "missing.ico",
        jobs=0,
    )
    errors = build_nuitka.verify_environment(bad_cfg)
    assert any("Entry point script not found" in err for err in errors)
    assert any("Icon file not found" in err for err in errors)
    assert any("--jobs must be at least 1" in err for err in errors)
    assert any("Missing Python module 'nuitka'" in err for err in errors)
    assert any("Missing Python module 'lotm'" in err for err in errors)
    assert not any("PySide6" in err for err in errors)


def test_build_nuitka_command_variants(tmp_path: Path) -> None:
    entry = tmp_path / "entry_point.py"
    out_dir = tmp_path / "dist"
    icon = tmp_path / "app.ico"
    expected_ver = build_nuitka.parse_numeric_version(__version__)

    # Default Windows standalone + MSVC.
    win_msvc = build_nuitka.BuildConfig(
        entry_point=entry,
        output_dir=out_dir,
        target_platform="win32",
        compiler="msvc",
        python_exe="python.exe",
    )
    cmd = build_nuitka.build_nuitka_command(win_msvc)
    assert cmd[:3] == ["python.exe", "-m", "nuitka"]
    assert "--mode=standalone" in cmd
    assert "--enable-plugin=pyside6" in cmd
    assert "--include-package=lotm" in cmd
    assert "--include-package=lotm_forge" in cmd
    assert f"--include-distribution-metadata={APP_SHORT_NAME}" in cmd
    assert "--include-package-data=lotm_forge.ui.resources.themes:*.qss" in cmd
    assert "--include-package-data=lotm_forge.ui.resources.icons:*.ico" in cmd
    assert f"--output-dir={out_dir}" in cmd
    assert f"--output-filename={APP_SHORT_NAME}.exe" in cmd
    assert f"--product-name={APP_NAME}" in cmd
    assert f"--product-version={expected_ver}" in cmd
    assert f"--file-version={expected_ver}" in cmd
    assert "--windows-console-mode=disable" in cmd
    assert "--msvc=latest" in cmd
    assert "--mingw64" not in cmd
    assert "--remove-output" not in cmd
    assert cmd[-1] == str(entry)

    # Windows onefile + mingw64 + icon + jobs + remove_build.
    win_mingw = build_nuitka.BuildConfig(
        entry_point=entry,
        output_dir=out_dir,
        mode="onefile",
        console_mode="attach",
        compiler="mingw64",
        icon_path=icon,
        jobs=6,
        remove_build=True,
        target_platform="win32",
    )
    cmd_mingw = build_nuitka.build_nuitka_command(win_mingw)
    assert "--mode=onefile" in cmd_mingw
    assert "--windows-console-mode=attach" in cmd_mingw
    assert "--mingw64" in cmd_mingw
    assert "--msvc=latest" not in cmd_mingw
    assert f"--windows-icon-from-ico={icon}" in cmd_mingw
    assert "--jobs=6" in cmd_mingw
    assert "--remove-output" in cmd_mingw

    # Windows auto compiler omits explicit compiler flags.
    win_auto = build_nuitka.BuildConfig(
        entry_point=entry,
        output_dir=out_dir,
        compiler="auto",
        target_platform="win32",
    )
    cmd_auto = build_nuitka.build_nuitka_command(win_auto)
    assert "--msvc=latest" not in cmd_auto
    assert "--mingw64" not in cmd_auto

    # Non-Windows platform omits Windows-only flags.
    linux_cfg = build_nuitka.BuildConfig(
        entry_point=entry,
        output_dir=out_dir,
        compiler="msvc",
        icon_path=icon,
        target_platform="linux",
    )
    cmd_linux = build_nuitka.build_nuitka_command(linux_cfg)
    assert not any(flag.startswith("--windows-") for flag in cmd_linux)
    assert "--msvc=latest" not in cmd_linux


def test_stage_dist_docs_and_create_release_zip(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "LICENSE").write_text("GPLv3", encoding="utf-8")
    (repo_root / "README.md").write_text("# Forge", encoding="utf-8")
    (repo_root / "THIRD_PARTY_NOTICES.md").write_text("Notices", encoding="utf-8")

    dist_dir = tmp_path / "entry_point.dist"
    nested = dist_dir / "themes"
    nested.mkdir(parents=True)
    (dist_dir / "lotm-forge.exe").write_bytes(b"MZ")
    (nested / "dark.qss").write_text("QWidget {}", encoding="utf-8")

    build_nuitka._stage_dist_docs(dist_dir, repo_root)
    assert (dist_dir / "LICENSE").read_text(encoding="utf-8") == "GPLv3"
    assert (dist_dir / "README.md").read_text(encoding="utf-8") == "# Forge"
    assert (dist_dir / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8") == (
        "Notices"
    )

    # Missing docs in an empty repo root are skipped safely.
    empty_dist = tmp_path / "empty.dist"
    empty_dist.mkdir()
    build_nuitka._stage_dist_docs(empty_dist, tmp_path / "no_docs_repo")
    assert list(empty_dist.iterdir()) == []

    # Release zip nests all files cleanly with POSIX separators.
    zip_path = tmp_path / "releases" / "lotm-forge-0.1.0-win64.zip"
    created = build_nuitka._create_release_zip(
        dist_dir,
        zip_path,
        "lotm-forge-0.1.0-win64",
    )
    assert created == zip_path
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
    assert names == {
        "lotm-forge-0.1.0-win64/LICENSE",
        "lotm-forge-0.1.0-win64/README.md",
        "lotm-forge-0.1.0-win64/THIRD_PARTY_NOTICES.md",
        "lotm-forge-0.1.0-win64/lotm-forge.exe",
        "lotm-forge-0.1.0-win64/themes/dark.qss",
    }


def test_resolve_build_env_sets_and_prepends_pythonpath(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src_dir = str(build_nuitka.REPO_ROOT / "src")

    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    env_empty = build_nuitka._resolve_build_env()
    assert env_empty["PYTHONPATH"] == src_dir
    assert env_empty["PYTHONUTF8"] == "1"
    assert env_empty["PYTHONIOENCODING"] == "utf-8"

    monkeypatch.setenv("PYTHONPATH", "C:\\extra")
    env_existing = build_nuitka._resolve_build_env()
    assert env_existing["PYTHONPATH"] == f"{src_dir}{os.pathsep}C:\\extra"


def test_run_build_preflight_dry_run_and_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    entry = tmp_path / "entry_point.py"
    entry.write_text("", encoding="utf-8")

    # Preflight failure aborts before subprocess.run.
    called: list[list[str]] = []

    def fail_if_called(
        cmd: list[str], **_kw: object
    ) -> subprocess.CompletedProcess[str]:
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(build_nuitka.subprocess, "run", fail_if_called)
    monkeypatch.setattr(build_nuitka, "verify_environment", lambda _c: ["Missing x"])

    bad_code = build_nuitka.run_build(
        build_nuitka.BuildConfig(entry_point=entry, output_dir=tmp_path / "out"),
    )
    assert bad_code == 1
    assert "[ERROR] Missing x" in capsys.readouterr().err
    assert called == []

    # Dry run prints command and exits 0 without invoking subprocess.run.
    monkeypatch.setattr(build_nuitka, "verify_environment", lambda _c: [])
    dry_code = build_nuitka.run_build(
        build_nuitka.BuildConfig(
            entry_point=entry,
            output_dir=tmp_path / "out",
            dry_run=True,
        ),
    )
    assert dry_code == 0
    assert "Nuitka command:" in capsys.readouterr().out
    assert called == []

    # Dry run handles legacy cp1252 Windows consoles without UnicodeEncodeError.
    cp1252_buf = io.BytesIO()
    cp1252_out = io.TextIOWrapper(cp1252_buf, encoding="cp1252")
    with monkeypatch.context() as mp:
        mp.setattr(sys, "stdout", cp1252_out)
        cp1252_code = build_nuitka.run_build(
            build_nuitka.BuildConfig(
                entry_point=entry,
                output_dir=tmp_path / "out",
                dry_run=True,
            ),
        )
    cp1252_out.flush()
    cp1252_text = cp1252_buf.getvalue().decode("cp1252")
    assert cp1252_code == 0
    assert "Nuitka command:" in cp1252_text
    assert "\\u0142" in cp1252_text
    cp1252_out.detach()

    # Non-zero subprocess exit code propagates directly.
    monkeypatch.setattr(
        build_nuitka.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 2),
    )
    fail_code = build_nuitka.run_build(
        build_nuitka.BuildConfig(entry_point=entry, output_dir=tmp_path / "out"),
    )
    assert fail_code == 2


def test_run_build_clean_standalone_zip_and_onefile(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    (fake_repo / "LICENSE").write_text("GPLv3", encoding="utf-8")
    (fake_repo / "README.md").write_text("# Forge", encoding="utf-8")
    monkeypatch.setattr(build_nuitka, "REPO_ROOT", fake_repo)
    monkeypatch.setattr(build_nuitka, "verify_environment", lambda _c: [])

    entry = tmp_path / "entry_point.py"
    entry.write_text("", encoding="utf-8")
    out_dir = tmp_path / "dist" / "nuitka"
    out_dir.mkdir(parents=True)
    stale_file = out_dir / "stale.tmp"
    stale_file.write_text("old", encoding="utf-8")

    def fake_standalone_run(
        cmd: list[str],
        **_kw: object,
    ) -> subprocess.CompletedProcess[str]:
        dist_dir = out_dir / "entry_point.dist"
        dist_dir.mkdir(parents=True, exist_ok=True)
        (dist_dir / f"{APP_SHORT_NAME}.exe").write_bytes(b"MZ")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(build_nuitka.subprocess, "run", fake_standalone_run)

    code = build_nuitka.run_build(
        build_nuitka.BuildConfig(
            entry_point=entry,
            output_dir=out_dir,
            mode="standalone",
            clean=True,
            create_zip=True,
        ),
    )
    assert code == 0
    assert not stale_file.exists()
    out_text = capsys.readouterr().out
    assert "Built standalone executable:" in out_text
    assert "Created release archive:" in out_text

    expected_zip = out_dir.parent / f"{APP_SHORT_NAME}-{__version__}-win64.zip"
    assert expected_zip.is_file()
    with zipfile.ZipFile(expected_zip, "r") as zf:
        root_name = f"{APP_SHORT_NAME}-{__version__}-win64"
        assert f"{root_name}/{APP_SHORT_NAME}.exe" in zf.namelist()
        assert f"{root_name}/LICENSE" in zf.namelist()

    # Onefile build prints onefile executable path cleanly.
    onefile_out = tmp_path / "onefile_dist"

    def fake_onefile_run(
        cmd: list[str],
        **_kw: object,
    ) -> subprocess.CompletedProcess[str]:
        onefile_out.mkdir(parents=True, exist_ok=True)
        (onefile_out / f"{APP_SHORT_NAME}.exe").write_bytes(b"MZ")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(build_nuitka.subprocess, "run", fake_onefile_run)
    onefile_code = build_nuitka.run_build(
        build_nuitka.BuildConfig(
            entry_point=entry,
            output_dir=onefile_out,
            mode="onefile",
        ),
    )
    assert onefile_code == 0
    assert "Built onefile executable:" in capsys.readouterr().out


def test_main_parses_cli_flags_and_invokes_run_build(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: list[Any] = []

    def fake_run_build(config: Any) -> int:
        captured.append(config)
        return 0

    monkeypatch.setattr(build_nuitka, "run_build", fake_run_build)

    out_dir = tmp_path / "custom_out"
    icon_file = tmp_path / "forge.ico"
    exit_code = build_nuitka.main(
        [
            "--output-dir",
            str(out_dir),
            "--mode",
            "onefile",
            "--console-mode",
            "force",
            "--compiler",
            "mingw64",
            "--icon",
            str(icon_file),
            "--jobs",
            "4",
            "--clean",
            "--remove-build",
            "--zip",
            "--dry-run",
        ],
    )
    assert exit_code == 0
    assert len(captured) == 1
    cfg = captured[0]
    assert cfg.output_dir == out_dir.resolve()
    assert cfg.mode == "onefile"
    assert cfg.console_mode == "force"
    assert cfg.compiler == "mingw64"
    assert cfg.icon_path == icon_file.resolve()
    assert cfg.jobs == 4
    assert cfg.clean is True
    assert cfg.remove_build is True
    assert cfg.create_zip is True
    assert cfg.dry_run is True


def test_resolve_icon_path_defaults_and_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    explicit = tmp_path / "custom.ico"
    assert build_nuitka.resolve_icon_path(explicit) == explicit.resolve()

    default_icon = tmp_path / "icon.ico"
    monkeypatch.setattr(build_nuitka, "DEFAULT_ICON_PATH", default_icon)
    assert build_nuitka.resolve_icon_path(None) is None

    default_icon.write_bytes(b"\x00\x00\x01\x00")
    assert build_nuitka.resolve_icon_path(None) == default_icon


def test_package_version_reads_pyproject_with_metadata_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import lotm_forge

    pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
    payload = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    assert __version__ == payload["project"]["version"]
    assert _resolve_version() == payload["project"]["version"]

    # When pyproject.toml is absent or mismatches, fall back to installed metadata.
    monkeypatch.setattr(
        lotm_forge, "__file__", str(tmp_path / "src" / "a" / "__init__.py")
    )
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda name: f"meta-{name}",
    )
    assert _resolve_version() == f"meta-{APP_SHORT_NAME}"

    wrong_pyproject = tmp_path / "pyproject.toml"
    wrong_pyproject.write_text(
        '[project]\nname = "other"\nversion = "9.9.9"\n', encoding="utf-8"
    )
    assert _resolve_version() == f"meta-{APP_SHORT_NAME}"

    no_version_pyproject = tmp_path / "pyproject.toml"
    no_version_pyproject.write_text(
        f'[project]\nname = "{APP_SHORT_NAME}"\n',
        encoding="utf-8",
    )
    assert _resolve_version() == f"meta-{APP_SHORT_NAME}"

    # Malformed pyproject.toml falls back gracefully instead of crashing import.
    bad_toml = tmp_path / "pyproject.toml"
    bad_toml.write_text("[project\nbroken = toml", encoding="utf-8")
    assert _resolve_version() == f"meta-{APP_SHORT_NAME}"
