# Lord of the Mods Forge (`lotm-forge`)

[![CI](https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/actions/workflows/ci.yml/badge.svg)][https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/actions/workflows/ci.yml](https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![UI](https://img.shields.io/badge/UI-PySide6_Qt_6-41CD52.svg?logo=qt&logoColor=white)](https://doc.qt.io/qtforpython-6/)
[![Platform](https://img.shields.io/badge/Platform-Windows_x64-0078D6.svg?logo=windows&logoColor=white)](https://www.microsoft.com/windows/)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

Desktop modding workbench for EA *The Battle for Middle-earth* games, built with PySide6 (Qt 6 Widgets) on top of [Lord of the Mods (`lord-of-the-mods`)](https://github.com/blazejchojnacki/Lord-of-the-Mods).

## Overview

`lotm-forge` is designed as a modern, safe desktop replacement for legacy BIG archive tools such as FinalBIG, while serving as a modular foundation for broader BFME modding workflows powered by the C++20 `lotm` library.

### v0.1.0 Scope (BIG Archive Workbench)

- **Archive Explorer:** Open and browse EA BIG4 (`.big`) archives in multi-tab workspaces through a sorted virtual directory tree with aggregated folder sizes, drag-and-drop support, Recent Files history, and live recursive substring/glob search.
- **Zero-Disk Preview:** Inspect text (`.ini`, `.inc`, `.str`, `.wnd`, etc.) and binary assets directly from archive streams with configurable memory caps and an extension-based preview registry.
- **Safe Extraction:** Extract single files, virtual subdirectories, or entire archives on background worker threads with throttled progress reporting, cooperative cancellation, and `lotm` security guards (Zip-Slip, ADS, symlink, and Zip-Bomb protection).
- **Directory Packing:** Pack mod workspaces into SAGE-compliant `.big` archives with inline path validation, deterministic ASCII index ordering, and automatic post-pack opening.

### Planned Modular Extensions

- **Overlay & Load-Order Inspector:** Resolve effective virtual file trees across stacked `.big` archives via `lotm.big.BigOverlay`.
- **Archive Diff & Delta Patching:** Compare archives visually and export standalone patch `.big` files via `lotm.big.BigDiff`.
- **INI / STR AST Workbench:** Pluggable semantic inspection, formatting, and mutation backed by `lotm.ini`.
- **Asset Viewers:** Extension-registered previews for `.dds`, `.map`, and `.w3d` assets.

## Architecture

The application is structured into three decoupled layers:

- `src/lotm_forge/core/`: Pure-Python domain layer (zero Qt imports) wrapping `lotm.big`, virtual tree construction, typed error translation, and atomic `%APPDATA%\lotm-forge` JSON settings.
- `src/lotm_forge/workers/`: Qt concurrency boundary (`QThreadPool`) managing lock-free `lotm` archive session leases, deferred safe closing, cooperative cancellation, and throttled progress signals.
- `src/lotm_forge/ui/`: Modular Qt Widgets shell separated into `models/` (virtualized tree and recursive filter/sort proxy), `views/` (archive tabs and pluggable preview registry), `dialogs/`, `widgets/` (dockable output log, status progress strip, welcome screen), and `controllers/` (workflow orchestration).

## Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+O` | Open `.big` archive(s) |
| `Ctrl+E` | Extract selected file or virtual folder |
| `Ctrl+Shift+E` | Extract entire active archive |
| `Ctrl+P` | Pack directory into `.big` archive |
| `Ctrl+W` | Close active archive tab |
| `Ctrl+Q` | Exit application |

## Requirements

- Windows 10 / 11 (x64)
- Python 3.12+
- `lord-of-the-mods >= 0.6.0` (installed from PyPI)
- `PySide6-Essentials >= 6.10.0`

## Installation and Development

Clone the repository:

```powershell
git clone https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge.git
```

Enter the project directory:

```powershell
cd Lord-of-the-Mods-Forge
```

Create and activate a virtual environment:

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

Install the package with development tools from PyPI:

```powershell
pip install -e ".[dev]"
```

Launch the application:

```powershell
python -m lotm_forge
```

## Quality Checks and Testing

Run Ruff lint checks across source, tests, and packaging scripts:

```powershell
ruff check src tests packaging
```

Verify Ruff formatting:

```powershell
ruff format --check src tests packaging
```

Run strict mypy type checking on the package:

```powershell
mypy
```

Run strict mypy type checking on packaging scripts:

```powershell
mypy packaging
```

Run the test suite and doctests with branch coverage (enforces the 95% coverage floor):

```powershell
pytest --doctest-modules src/lotm_forge tests --cov=lotm_forge --cov-report=term-missing
```

## Building a Standalone Windows Executable

Install the optional Nuitka build dependency (requires Visual Studio / MSVC Build Tools on Windows):

```powershell
pip install -e ".[build]"
```

Preview the resolved Nuitka command without compiling:

```powershell
python packaging/build_nuitka.py --dry-run
```

Build a clean standalone Windows distribution and portable `.zip` archive under `dist/`:

```powershell
python packaging/build_nuitka.py --clean --zip
```

## Changelog

See [CHANGELOG.md](docs/CHANGELOG.md) for the release history.

## License

This project is licensed under the GNU General Public License v3.0 or later (`GPL-3.0-or-later`). See the `LICENSE` file for the full license text.

## Acknowledgments

Developed with architectural and implementation assistance from Google Gemini.
