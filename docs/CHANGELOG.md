# Lord of the Mods Forge — Changelog

All notable changes to the Lord of the Mods Forge (`lotm-forge`) project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-05

### Added
- **Multi-Archive `BigOverlay` Workspaces (`lotm.big.BigOverlay`)**:
  - Pure-Python `BigOverlaySession` (`core/overlay.py`) wrapping `lotm.big.BigOverlay.from_directory` and `from_archives` with winning-entry previews, overwrite preflight scans, and direct or transactional `safe_mode` winning-entry extraction.
  - Background `OpenOverlayJob` (`workers/overlay_jobs.py`) with `CancelToken` checkpoints and leak-free `BaseException` handle cleanup.
  - Extended `ArchiveTreeModel` and `ArchiveFilterProxyModel` with optional **Source Archive** and **Overrides** columns, **Overridden only** toggle, and **Source Archive** dropdown filtering.
  - `OverlayTab`, `OverlayConfigDialog` (assemble and reorder SAGE `.big` load-order stacks via buttons or drag-and-drop), and `OverlayController` with in-place overlay reload, **File -> Open Recent Overlay** history, folder drag-and-drop mounting, and source-archive context-menu actions (`Open Source Archive`, `Copy Source Archive Path`).
- **Archive Comparison & Delta Patcher (`lotm.big.BigDiff`)**:
  - Pure-Python `BigDiffService`, `compare_archives`, `create_delta_patch`, and immutable `DiffSummary`/`DiffEntryInfo` snapshots (`core/diff.py`) resolving base and target sizes and signed byte deltas in a single pass.
  - Multi-session `_SessionLease` tracking in `JobManager` and `BaseJob` so dual-archive workers safely lease and defer closing both sessions.
  - Background `CompareArchivesJob`, `ReadDiffPreviewJob`, and `CreatePatchJob` (`workers/diff_jobs.py`).
  - Virtualized `DiffTableModel`/`DiffFilterProxyModel`, `CompareArchivesDialog` (open-archive pre-fill, swap, glob filter, inline validation), `DiffTab` (category count toggles, **Side-by-Side** `PreviewRegistry` preview with toggleable synchronized vertical scrolling, syntax-highlighted **Unified Diff** text mode, context-menu version extraction, and one-click **Export Delta Patch (.big)...**), `ExportPatchDialog` (entry/size summary, removed-entry deletion notice, overwrite confirmation, and open-after-export option), and `DiffController`.
- **Transactional Safe Extraction & Overwrite Preflight (`lotm == 0.7.0`)**:
  - `OverwriteEntryInfo`, `BigArchiveSession.find_overwrites`, and `BigArchiveSession.extract(..., safe_mode=...)` backed by `lotm` v0.7.0 transactional staging and rollback.
  - Pure-Python `validate_extract_target` (`core/paths.py`) enforcing Zip-Slip, drive/ADS, reserved Windows device name, trailing dot/space, staging-prefix, symlink, and containment checks for overlay extraction.
  - Atomic multi-path `WritePathGuard.acquire_open_archives` / `release_open_archives` protecting all mounted overlay archives and both sides of an active diff against overwrite.
  - `CheckOverwritesJob` preflight and `OverwriteConflictDialog` with expandable conflict table, directory-collision warnings, and disabled **Overwrite** confirmation when directory collisions would fail extraction.
  - `AppSettings.safe_extraction` (enabled by default) with a **Preferences** toggle (`Edit -> Preferences...`, `Ctrl+,`).
- **Multi-Tab MainWindow, CLI & Dual-Theme Polish**:
  - Generalized `MainWindow` to host `ArchiveTab`, `OverlayTab`, and `DiffTab` workspaces uniformly with multi-lease deferred teardown, **File -> Open Overlay Folder...** (`Ctrl+Shift+O`), **File -> Open Custom Overlay...**, **File -> Open Recent Overlay**, **Archive -> Compare Archives...** (`Ctrl+D`), **Archive -> Export Delta Patch (.big)...**, **Archive -> Overlay Load Order...**, folder drag-and-drop onto the window, and quick-launch buttons on `WelcomeView`.
  - Added repeatable `--overlay DIR` and `--diff BASE TARGET` startup CLI flags.
  - Updated `dark.qss` and `light.qss` with high-contrast semantic rules for overlay bars, diff status toggle chips, and conflict banners.

### Changed
- Pinned exact `lord-of-the-mods==0.7.0` dependency (replacing `>= 0.6.0`) so each `lotm-forge` version binds deterministically to its tested `lotm` release.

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

[0.2.0]: https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/releases/tag/v0.2.0
[0.1.0]: https://github.com/blazejchojnacki/Lord-of-the-Mods-Forge/releases/tag/v0.1.0
