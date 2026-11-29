# Lord of the Mods Forge
# Changelog

All notable changes to the Lord of the Mods Forge (`lotm-forge`) project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-11-29

### Added
- **Core Archive Facade (`lotm_forge.core`)**:
  - `BigArchiveSession` and `ArchiveSessionProtocol` wrapping `lotm.big` with typed `ForgeError` translation (`ArchiveNotFoundError`, `ArchiveFormatError`, `ArchiveSecurityError`, `ArchiveValidationError`, `ArchiveIOError`, `OperationCancelledError`) and deterministic native handle release on `close()`.
  - `build_archive_tree` constructing case-insensitive sorted virtual directory hierarchies with aggregated folder sizes, file counts, and subtree glob filters.
  - Atomic `%APPDATA%\lotm-forge\settings.json` persistence (`SettingsStore` / `AppSettings`) storing MRU recent files, dialog directories, preview memory caps, theme selection, and window layout state.
  - Re-exported `LOTM_VERSION` from `lotm_forge.core` to keep UI layers decoupled from native `lotm` bindings.
- **Background Concurrency Layer (`lotm_forge.workers`)**:
  - `QThreadPool`-backed `JobManager` enforcing per-session active-job leases, deferred safe session closing, cooperative cancellation via `CancelToken`, and 50 ms `ProgressThrottler` rate limiting.
  - Background `QRunnable` jobs for opening archives (`OpenArchiveJob`), reading capped previews (`ReadPreviewJob`), extracting full/filtered archives (`ExtractArchiveJob`), streaming single entries atomically (`ExtractEntryJob`), and packing directories (`PackDirectoryJob`).
- **Desktop BIG Archive Workbench (`lotm_forge.ui`)**:
  - Dockable dark Fusion `MainWindow` shell composed of `WelcomeView`, `OutputLogDock`, `JobStatusStrip`, `ArchiveController`, multi-tab `ArchiveTab` workspaces, drag-and-drop `.big` opening, and Recent Files MRU tracking.
  - Virtualized `ArchiveTreeModel` (`Name`, `Size`, `Type`, `Offset`) and recursive `ArchiveFilterProxyModel` supporting substring and glob search with directories-first sorting.
  - Extensible `PreviewRegistry` with built-in zero-disk `TextPreviewWidget` (UTF-8/BOM/UTF-16/Windows-1252/Latin-1 fallbacks + truncation notices) and fallback `HexPreviewWidget`.
  - Context menu, toolbar, and Archive menu workflows for **Extract Selected...** (`Ctrl+E`), **Extract All...** (`Ctrl+Shift+E`), and **Pack Directory...** (`Ctrl+P`) via `PackDirectoryDialog` with inline path validation and automatic post-pack opening.
- **Entry Point, Diagnostics, and Windows Packaging**:
  - CLI entry point (`python -m lotm_forge` / `lotm-forge`) supporting `--debug`, `--version`, startup archive arguments, rotating log files, and `faulthandler` native crash logs.
  - Repeatable Windows standalone/onefile Nuitka packaging script (`packaging/build_nuitka.py`) with MSVC support, bundled QSS themes, GPLv3 license staging, and portable `.zip` archiving.
  - Windows GitHub Actions CI (`ruff check`, `ruff format --check`, strict `mypy`, headless `pytest-qt` with 95% branch coverage floor) and tag-driven GitHub Release workflow.
