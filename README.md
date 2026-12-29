# Lord of the Mods Forge (`lotm-forge`)

[![CI](https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/actions/workflows/ci.yml/badge.svg)](https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![UI](https://img.shields.io/badge/UI-PySide6_Qt_6-41CD52.svg?logo=qt&logoColor=white)](https://doc.qt.io/qtforpython-6/)
[![Platform](https://img.shields.io/badge/Platform-Windows_x64-0078D6.svg?logo=windows&logoColor=white)](https://www.microsoft.com/windows/)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

Desktop modding workbench for EA *The Battle for Middle-earth* games, built with PySide6 (Qt 6 Widgets) on top of [Lord of the Mods (`lord-of-the-mods`)](https://github.com/blazejchojnacki/Lord-of-the-Mods).

## Overview

`lotm-forge` is designed as a modern, safe desktop replacement for legacy BIG archive tools such as FinalBIG, while serving as a modular foundation for broader BFME modding workflows powered by the C++20 `lotm` library.

### Current Scope (v0.4.0 — BIG Archive, Overlay, Diff, INI/INC/STR & Workspace Intelligence Workbench)

- **Archive Explorer:** Open and browse EA BIG4 (`.big`) archives in multi-tab workspaces through a sorted virtual directory tree with aggregated folder sizes, drag-and-drop support, Recent Files history, and live recursive substring/glob search.
- **Structured INI / INC / STR Workbench (`lotm.ini`, `lotm.strings`, `lotm.pipeline`):**
  - Open standalone `.ini`, `.inc`, and `.str` files (**File -> Open Config File...**, `Ctrl+Alt+O`, **File -> Open Recent Config**, drag-and-drop, or startup CLI arguments) or launch directly from any archive/overlay preview or tree context menu (**Open in Editor...**).
  - **3-Pane INI / INC AST Editor (`IniEditorTab`):** Virtualized outline tree with recursive search, schema-filtered child block insertion and drag-and-drop reordering (`DelimiterGroup.can_nest()`, `MAX_INI_DEPTH`, cross-tab MIME UUID isolation), context-sensitive node inspector (`ConstructLevel`, `StatementNode`, `IncludeNode`, `DefineNode`, `CommentNode`, multiline `ScriptNode`), debounced dual-theme `SageIniHighlighter` live formatted preview, collapsible `IniDiagnostic` / `repair()` banner, and configurable **Preserve** / **Canonical** formatting (`FormatOptionsDialog`).
  - **STR Localization Editor (`StrEditorTab`):** Virtualized table (`Category`, `Identifier`, `Text Preview`, `Comment`), category/search/**Duplicates Only** filters, multiline `\n` rendered preview, duplicate-key override warning badge, row CRUD/reordering, and `StrFormatOptions` formatting.
  - **Staged Archive Editing & Patch Export:** Pressing `Ctrl+S` on an archive- or overlay-backed editor stages bytes into a per-workspace `StagedPatchStore` (surfacing `#stagedChangesBar` on `ArchiveTab` / `OverlayTab`) without mutating open `.big` files; export as a minimal **Delta Patch (.big)** or constant-memory **Full Rebuilt Archive (.big)** via `ExportStagedPatchDialog`, or save a standalone copy to disk (`Ctrl+Shift+S`). Explicit legacy `cp1252` -> UTF-8 fallback warnings, automatic no-op unstaging, per-tab `QUndoStack` synchronized via `QUndoGroup`, and ordered close confirmation with async save/export deferral protect user edits.
- **SAGE Load-Order Overlays (`BigOverlay`):** Mount an entire game/mod directory in alphabetical SAGE load order (**File -> Open Overlay Folder...**, `Ctrl+Shift+O`, **File -> Open Recent Overlay**, or drag-and-drop a folder containing `.big` files onto the window) or assemble and drag-reorder a custom `.big` stack (**File -> Open Custom Overlay...**). Inspect winning **Source Archive** and **Overrides** columns, filter by **Overridden only** or source archive, reload load orders in-place, and jump straight to any winning source `.big` archive.
- **Archive Comparison & Delta Patcher (`BigDiff`):** Compare any two `.big` archives (**Archive -> Compare Archives...**, `Ctrl+D`) with categorized **Added**, **Modified**, **Removed**, and **Unchanged** filter chips, inline **Side-by-Side** (with toggleable synchronized scrolling) and syntax-highlighted **Unified Diff** previews, per-version extraction, and guided **Export Delta Patch (.big)...** (`ExportPatchDialog` with payload summary, deletion notice, overwrite confirmation, and open-after-export option).
- **Zero-Disk Pluggable Previews:** High-priority `IniPreviewWidget` and `StrPreviewWidget` (syntax-highlighted raw/formatted toggle, collapsible outline/table preview, diagnostic/duplicate badges, **Open in Editor...**) alongside `TextPreviewWidget` and `HexPreviewWidget`, reading bounded byte prefixes directly from archive and overlay streams with configurable memory caps.
- **Transactional Safe Extraction & Overwrite Preflight:** Extract single files, virtual subdirectories, or entire archives/overlays on background worker threads with native `lotm.big` overwrite preflight (`OverwriteConflictDialog` highlighting file and directory collisions), transactional `safe_mode` staging and rollback on cancel/error (enabled by default in Preferences), multi-path `WritePathGuard` conflict protection, and `lotm` security guards (Zip-Slip, ADS, reserved Windows device names, symlink, and Zip-Bomb protection).
- **Directory Packing:** Pack mod workspaces into SAGE-compliant `.big` archives with inline path validation, existing-archive overwrite confirmation, open-archive overwrite protection, deterministic ASCII index ordering, and automatic post-pack opening.
- **Workspace Intelligence & Cross-File Diagnostics (`lotm.workspace`):**
  - **Mod Workspace Explorer (`WorkspaceFolderTab`):** Open disk mod directories (**File -> Open Mod Workspace...**, `Ctrl+Alt+W`, **File -> Open Recent Workspace**, drag-and-drop mod folders, `WelcomeView`, or repeatable `--workspace DIR` CLI flags) with symlink/junction-safe tree browsing, bounded disk previews (`ReadDiskPreviewJob`), archive mounting enabled by default (`include_archives=True`), and context-menu actions (**Open in Editor...**, **Find References**, **Analyze Workspace**, **Reveal in Explorer**, **Copy Relative Path**, **Refresh Folder**, **Pack This Folder...**).
  - **Cross-File Diagnostics (`ProblemsDock`):** Collapsible bottom dock grouping all 13 `ProblemCategory` diagnostic types (including `PARSE_ERROR`, `UNRESOLVED_INCLUDE`, `MISSING_CONSTRUCT_REF`, `MISSING_STR_REF`, `MISSING_SCRIPT_REF`, `SCRIPT_DIAGNOSTIC`, `ORPHAN_*`, `DUPLICATE_*` with patch-chain inspector, and `OVERLAY_SHADOW`), workspace dropdown, **Pin** toggle, category count chips, stale-index banner, scope/Lua-dialect options (`WorkspaceAnalysisDialog`), and live incremental updates on disk save or archive staging.
  - **References, Symbol Picker & Navigation (`ReferencesDock`, `FindSymbolDialog`):** Trace constructs, `#define` macros, `#include` files (with **Transitive** toggle), and `.str` keys from editor context menus or **Workspace -> Find Symbol / References...** (`Ctrl+Alt+F`), with double-click (or Enter) jump navigation directly to target AST blocks, properties, or `.str` rows.
  - **Game Load-Order Resolution (`ResolveLoadOrderDialog`):** Launch **Workspace -> Resolve Game Load Order...** to inspect resolved base, language, and `-mod` layers and open the resulting stack as a `BigOverlay` or mod workspace.
- **Background Tasks & Preferences:** Monitor concurrent user operations from the compact status strip or the expandable **Background Tasks** dock (`View -> Background Tasks`) with per-job progress bars and cancellation, and configure live dark/light theming, preview memory caps, transactional safe extraction, and active-job exit confirmation via **Edit -> Preferences...** (`Ctrl+,`).

### Planned Modular Extensions

See [ROADMAP.md](docs/ROADMAP.md) for the full versioned specification:

- **v0.5.0 — SAGE Lua Workbench:** Standalone `.lua` and embedded `BeginScript ... EndScript` validation and formatting via `lotm.lua`.
- **v0.6.0+ — Binary Asset Viewers:** Extension-registered previews for `.dds`/`.tga`, `.map`, and `.w3d` assets.

## Architecture

The application is structured into three decoupled layers:

- `src/lotm_forge/core/`: Pure-Python domain layer (zero Qt imports) wrapping `lotm.big` (`BigArchiveSession`, `BigOverlaySession`, `BigDiffService`), `lotm.ini` (`IniDocumentSession`, `IniSchemaValidator`), `lotm.strings` (`StrDocumentSession`), `lotm.pipeline` (`StagedPatchStore`, `export_staged_archive`), `lotm.workspace` (`WorkspaceIndexService`, `WorkspaceIndexHandle`, `resolve_game_load_order`, `build_workspace_folder_tree`, `read_disk_preview`), `format_options.py`, unified OS/virtual path helpers (`paths.py`), virtual tree construction, atomic multi-path write-conflict protection (`WritePathGuard`), typed error translation (`WorkspaceError`), and bounded atomic `%APPDATA%\lotm-forge` JSON settings.
- `src/lotm_forge/workers/`: Qt concurrency boundary (`QThreadPool`) managing single- and multi-session lock-free `lotm` archive leases, deferred safe closing, off-thread preview preparation, immutable-bytes INI/STR open/format/save/export workers (`ini_jobs.py`), background workspace scanning/preview/indexing/update/trace/load-order workers (`workspace_jobs.py`), `JobCategory` (`USER` vs. `BACKGROUND`) routing, cooperative cancellation, and throttled progress signals.
- `src/lotm_forge/ui/`: Modular Qt Widgets shell separated into `models/` (virtualized archive tree, diff table, INI AST tree, STR table, problems tree, references table, and filter/sort proxies), `commands/` (`NodePath`/row-addressed `QUndoCommand` subclasses), `views/` (`WorkspaceTabProtocol`, `ArchiveTab`, `OverlayTab`, `DiffTab`, `WorkspaceFolderTab`, `IniEditorTab`, `StrEditorTab`, and pluggable preview registry with `IniPreviewWidget`, `StrPreviewWidget`, `SageIniHighlighter`), `dialogs/` (`PackDirectoryDialog`, `OverlayConfigDialog`, `CompareArchivesDialog`, `ExportPatchDialog`, `ExportStagedPatchDialog`, `FormatOptionsDialog`, `FindSymbolDialog`, `WorkspaceAnalysisDialog`, `ResolveLoadOrderDialog`, `OverwriteConflictDialog`, `PreferencesDialog`), `widgets/` (`OutputLogDock`, `TasksDock`, `ProblemsDock`, `ReferencesDock`, `JobStatusStrip`, `WelcomeView`), and `controllers/` (`ArchiveController`, `OverlayController`, `DiffController`, `EditorController`, `WorkspaceController`).

## Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+O` | Open `.big` archive(s) |
| `Ctrl+Alt+O` | Open `.ini`, `.inc`, or `.str` config file(s) |
| `Ctrl+Alt+W` | Open mod workspace folder |
| `Ctrl+Shift+O` | Open directory as a SAGE `.big` overlay |
| `Ctrl+Shift+A` | Analyze active workspace |
| `Ctrl+Alt+F` | Find symbol / references across workspace |
| `Ctrl+S` | Save disk editor or stage archive/overlay edits |
| `Ctrl+Shift+S` | Save copy of active editor document to disk |
| `Ctrl+Z` | Undo active editor command |
| `Ctrl+Y` / `Ctrl+Shift+Z` | Redo active editor command |
| `Ctrl+Shift+R` | Revert active editor document to original bytes |
| `Ctrl+Shift+F` | Format active INI/INC/STR document |
| `Ctrl+D` | Compare two `.big` archives (`BigDiff`) |
| `Ctrl+,` | Open Preferences dialog |
| `Ctrl+E` | Extract selected file or virtual folder |
| `Ctrl+Shift+E` | Extract entire active archive or overlay |
| `Ctrl+P` | Pack directory into `.big` archive |
| `Ctrl+W` / `Ctrl+F4` | Close active workspace tab |
| `Ctrl+Q` | Exit application |

## Download and Run (Windows Standalone)

For end users on Windows 10 / 11 (x64) without a Python environment:

1. Download `lotm-forge-<version>-win64.zip` and `SHA256SUMS.txt` from [GitHub Releases](https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/releases).
2. Extract the `.zip` archive to any writable folder.
3. Launch `lotm-forge.exe` (or drop `.big`, `.ini`, `.inc`, `.str` files or mod folders onto the window, or pass file paths, `--overlay DIR`, `--workspace DIR`, and `--diff BASE TARGET` on the command line).

## Requirements (From Source)

- Windows 10 / 11 (x64)
- Python 3.12+
- `lord-of-the-mods == 0.10.0` (installed from PyPI; each `lotm-forge` release pins an exact tested `lotm` version)
- `PySide6-Essentials >= 6.10.0`

## Development Installation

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

Run strict mypy type checking on the test suite:

```powershell
mypy tests
```

Run the test suite and doctests with branch coverage (enforces the 95% coverage floor):

```powershell
$env:QT_QPA_PLATFORM="offscreen"; $env:PYTHONFAULTHANDLER="1"; pytest --doctest-modules src/lotm_forge tests --cov=lotm_forge --cov-report=term-missing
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

## Documentation & Changelog

- [Roadmap](docs/ROADMAP.md) — delivered milestones, upcoming v0.5.0+ feature tracks, and architectural boundaries.
- [Changelog](docs/CHANGELOG.md) — release history.
- [Security Policy](SECURITY.md) — vulnerability reporting and archive safety model.
- [Third-Party Notices](THIRD_PARTY_NOTICES.md) — licenses for redistributed runtime components.

## License

This project is licensed under the GNU General Public License v3.0 or later (`GPL-3.0-or-later`). See the [`LICENSE`](LICENSE) file for the full license text.

## Acknowledgments

Developed with architectural and implementation assistance from Google Gemini.
