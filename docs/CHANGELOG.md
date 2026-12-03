# Lord of the Mods Forge — Changelog

All notable changes to the Lord of the Mods Forge (`lotm-forge`) project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-02

### Added
- **Core Archive Facade (`lotm_forge.core`)**:
  - Added PEP 561 `py.typed` marker for downstream typed consumers.
  - `BigArchiveSession` and `ArchiveSessionProtocol` wrapping `lotm.big` with typed `ForgeError` translation (`ArchiveNotFoundError`, `ArchiveFormatError`, `ArchiveSecurityError`, `ArchiveValidationError`, `ArchiveIOError`, `OperationCancelledError`) and deterministic native handle release on `close()`.
  - `core/paths.py` centralizing OS filesystem path resolution, normalized prefix comparisons, and EA BIG4 virtual path normalization (`normalize_virtual_path`).
  - `WritePathGuard` providing thread-safe filesystem lease coordination to block overwriting open `.big` archives, opening archives under active writes, and overlapping concurrent write destinations.
  - `build_archive_tree` constructing case-insensitive sorted virtual directory hierarchies with aggregated folder sizes, file counts, and subtree glob filters.
  - Atomic `%APPDATA%\lotm-forge\settings.json` persistence (`SettingsStore` / `AppSettings`) storing MRU recent files, dialog directories, bounded preview memory caps (`MIN_PREVIEW_MAX_*` / `MAX_PREVIEW_MAX_*`), theme selection, exit confirmation preference (`confirm_exit_with_active_jobs`), and window layout state.
  - Re-exported `LOTM_VERSION` from `lotm_forge.core` to keep UI layers decoupled from native `lotm` bindings.
- **Background Concurrency Layer (`lotm_forge.workers`)**:
  - `QThreadPool`-backed `JobManager` enforcing per-session active-job leases, deferred safe session closing, `JobCategory` separation (`USER` vs. `BACKGROUND`), cooperative cancellation via `CancelToken`, and 50 ms `ProgressThrottler` rate limiting.
  - Background `QRunnable` jobs for opening archives (`OpenArchiveJob`), reading capped previews (`ReadPreviewJob`, categorized as `JobCategory.BACKGROUND`), extracting full/filtered archives (`ExtractArchiveJob`), streaming single entries atomically (`ExtractEntryJob`), and packing directories (`PackDirectoryJob`).
- **Desktop BIG Archive Workbench (`lotm_forge.ui`)**:
  - Dockable Fusion `MainWindow` shell (dark `dark.qss` and Fusion Light `light.qss` themes with Win32 DWM title-bar styling) composed of `WelcomeView`, `OutputLogDock`, collapsible `TasksDock` (`View -> Background Tasks`), `JobStatusStrip`, `ArchiveController`, multi-tab `ArchiveTab` workspaces, drag-and-drop `.big` opening, Recent Files MRU tracking, **Help -> Open Logs Folder**, standard Windows shortcuts (`Ctrl+W`/`Ctrl+F4`, `Ctrl+Q`, `Ctrl+,`), and optional active-job exit confirmation.
  - `PreferencesDialog` (`Edit -> Preferences...`, `Ctrl+,`) enabling live theme switching, KiB-aligned bounded text/hex preview memory caps, exit confirmation toggling, and default restoration without restarting.
  - Virtualized `ArchiveTreeModel` (`Name`, `Size`, `Type`, `Offset`) with standard Qt folder/file icons and recursive `ArchiveFilterProxyModel` supporting substring and glob search with directories-first sorting.
  - Extensible `PreviewRegistry` with built-in zero-disk `TextPreviewWidget` (UTF-8/BOM/UTF-16/Windows-1252/Latin-1 fallbacks + truncation notices) and fallback `HexPreviewWidget`.
  - Context menu, toolbar, and Archive menu workflows for **Extract Selected...** (`Ctrl+E`), **Extract All...** (`Ctrl+Shift+E`), and **Pack Directory...** (`Ctrl+P`) via `PackDirectoryDialog` with inline path validation, existing-archive overwrite confirmation, and automatic post-pack opening.
- **Entry Point, Diagnostics, and Windows Packaging**:
  - CLI entry point (`python -m lotm_forge` / `lotm-forge`) supporting `--debug`, `--version`, startup archive arguments, rotating log files, `faulthandler` native crash logs, and clean Qt event-drain teardown.
  - Repeatable Windows standalone/onefile Nuitka packaging script (`packaging/build_nuitka.py`) with MSVC support, bundled QSS themes and icons, GPLv3 license and `THIRD_PARTY_NOTICES.md` staging, and portable `.zip` archiving.
  - Windows GitHub Actions CI (`ruff check`, `ruff format --check`, strict `mypy` on package/packaging/tests, Nuitka dry-run preflight, headless `pytest-qt` with 95% branch coverage floor) and tag-driven GitHub Release workflow, plus `SECURITY.md` and Dependabot configuration.

### Known Limitations
- Single-entry extraction (`ExtractEntryJob`) writes to a temporary file and commits atomically on completion. Multi-file directory/folder extraction (`ExtractArchiveJob`) stops cooperatively on cancellation and may leave partially extracted files on disk until `lotm` v0.7.0 introduces native C++ `safe_mode` rollback and overwrite detection.

[0.1.0]: https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/releases/tag/v0.1.0
