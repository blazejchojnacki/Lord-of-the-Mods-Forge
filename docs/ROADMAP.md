# Lord of the Mods Forge — Roadmap

Architectural and feature roadmap for **Lord of the Mods Forge (`lotm-forge`)**, anchored to public APIs in [`lord-of-the-mods` (`lotm`)](https://github.com/blazejchojnacki/Lord-of-the-Mods).

## Guiding Architectural Invariants

Every upcoming milestone preserves the three-layer architecture established in v0.1.0:

1. **`src/lotm_forge/core/` (Pure Python, zero Qt imports):** Protocol-based facades over public `lotm` packages (`lotm.big`, `lotm.ini`, `lotm.pipeline`, `lotm.workspace`, and future `lotm.lua`), frozen `slots=True` snapshots, `ForgeError` translation, `core/paths.py`, and `WritePathGuard` multi-path lease safety.
2. **`src/lotm_forge/workers/` (Qt concurrency boundary):** All native `lotm` I/O, diffing, parsing, formatting, indexing, and repacking run inside `BaseJob` subclasses via `JobManager` with `_SessionLease` handle protection, `JobCategory` (`USER` vs. `BACKGROUND`), `CancelToken`, and throttled progress.
3. **`src/lotm_forge/ui/` (PySide6 Widgets shell):** Thin `MainWindow` shell delegating workflows to dedicated `ui/controllers/` classes, virtualized `QAbstractItemModel` / `QSortFilterProxyModel` views verified with `qtmodeltester`, pluggable `BasePreviewWidget` viewers in `PreviewRegistry`, and dual-theme legibility (dark QSS + default Fusion light).

---

## v0.1.0 — BIG4 Archive Workbench (Baseline)

- **Powered by:** `lotm.big` (`BigArchive`, `pack`).
- **Delivered:** Multi-tab `.big` explorer, virtualized recursive search/sort tree, zero-disk `TextPreviewWidget` and `HexPreviewWidget`, atomic single-entry extraction, full/filtered extraction, directory packing with inline validation and overwrite confirmation, `WritePathGuard`, compact `JobStatusStrip` + expandable `TasksDock`, `PreferencesDialog`, and Nuitka Windows standalone packaging.

---

## v0.2.0 — Multi-Archive Workflows (`BigOverlay` & `BigDiff`)

- **Powered by:** `lotm.big` (`BigOverlay`, `BigOverlayEntry`, `BigDiff`, `BigDiffResult`), plus optional `lotm` v0.7.0 `safe_mode` transactional extraction & native overwrite detection.
- **Core (`core/`):**
  - `BigOverlaySession` implementing `ArchiveSessionProtocol` (and extraction support) over `lotm.big.BigOverlay.from_directory` / `from_archives` / `mount`, surfacing `source_archive` and `override_count` metadata on entries.
  - `BigDiffService` wrapping `lotm.big.BigDiff.compare` and `BigDiff.create_patch` with frozen `DiffSummary` / `DiffEntryInfo` snapshots.
  - Multi-path `WritePathGuard` lease helpers so all mounted `.big` files inside an open overlay are protected against overwrite until the overlay tab closes.
  - Optional integration with `lotm` v0.7.0 `safe_mode` flag and native overwrite-conflict preflight (expandable conflict list dialog) plus a Preferences toggle.
- **Workers (`workers/`):**
  - `OpenOverlayJob`, `CompareArchivesJob`, and `CreatePatchJob` (`JobCategory.USER`) with `CancelToken` checkpoints and throttled progress.
- **UI (`ui/`):**
  - `OverlayController` and `OverlayTab` (or generalized `ArchiveTab` / `ArchiveTreeModel` columns showing **Source Archive** and **Overrides**, plus load-order inspector/reorder dialog).
  - `DiffController` and `DiffTab` displaying categorized **Added**, **Modified**, **Removed**, and **Unchanged** entries with filter toggles, inline side-by-side preview, and one-click **Export Delta Patch (.big)...**.

---

## v0.3.0 — Structured INI / INC / STR Workbench

- **Powered by:** `lotm.ini` (`ConstructFile`, `ConstructLevel`, `ScriptNode`, `IncludeNode`, `DefineNode`, `StatementNode`, `CommentNode`, `StrDocument`, `StrEntry`, `DelimiterGroup`, `FormatOptions`, `parse_ini`, `parse_str`, `format_ini`) and `lotm.pipeline` (`ArchiveEditor`, `FormatConfigStage`, `TransformResult`).
- **Core (`core/`):**
  - Domain-specific `IniError` / `IniValidationError` subclasses in `core/errors.py` translating `lotm.ini.IniParseError`.
  - Pure-Python `IniDocumentSession` and `StrDocumentSession` facades over disk files or zero-copy `BigArchive` / `BigOverlay` entries, plus `PipelinePatchSession` wrapping `lotm.pipeline.ArchiveEditor` for saving edits back to disk or exporting standalone delta patch `.big` archives.
  - Note on `StableVector` memory hygiene: `lotm.ini` retains retired nodes until the owning `ConstructFile` / `StrDocument` is garbage-collected; explicit **Revert** and **Save** operations reconstruct a fresh document handle so long editing sessions stay memory-bounded.
- **Workers (`workers/`):**
  - `ParseIniJob`, `FormatIniJob`, `SaveIniJob`, and `ExportPipelinePatchJob`.
- **UI (`ui/`):**
  - High-priority `IniPreviewWidget` / `StrPreviewWidget` registered in `PreviewRegistry` (superseding generic `TextPreviewWidget` on `.ini`, `.inc`, `.str`), plus full-tab **INI / STR Editor** mode.
  - **Structured Block Workspace (non-linear):** A custom `QAbstractItemModel` (`IniAstModel`) over `ConstructFile` / `ConstructLevel` where blocks and statements are **selectable, collapsible, and schema-validated draggable** (enforcing `DelimiterGroup` level rules, non-stackable `AddModule`/`ReplaceModule`/`InheritableModule` wrappers, and `MAX_INI_DEPTH = 16`), paired with a synchronized property inspector and formatted source preview.
  - **Command History (`Edit` menu):** Per-tab `QUndoStack` wiring **Edit -> Undo** (`Ctrl+Z`), **Edit -> Redo** (`Ctrl+Y`), and **Edit -> Revert** (reloading unmodified source bytes with dirty-state confirmation).
  - Configurable `FormatOptions` dialog / toolbar presets (including `--canonical` equivalent).

---

## v0.4.0 — Workspace Intelligence & Cross-File Diagnostics

- **Powered by:** `lotm.workspace` (`WorkspaceSource`, `WorkspaceIndex`, `PreprocessorIndex`, `index_workspace`, `trace_construct_usage`, `trace_str_usage`, `analyze_workspace`, `WorkspaceDiagnosticReport`).
- **Core & Workers:**
  - `WorkspaceIndexService` and background `IndexWorkspaceJob` / `AnalyzeWorkspaceJob` / `TraceUsageJob` supporting disk mod roots, single `.big` archives, and `BigOverlay` load-order stacks.
- **UI (`ui/`):**
  - Dockable **Problems / Diagnostics** panel grouping parse errors, unresolved `#include`s, orphan constructs/includes/strings, missing construct/`.str` references, SAGE incremental-patching duplicate chains (`DuplicateConstructDiagnostic` showing effective merged properties and overrides), and overlay shadowing.
  - **Find All References** panel and click-to-jump navigation from diagnostics or `#include` / `#define` nodes directly into the corresponding file and AST block.

---

## v0.5.0 — SAGE Lua Workbench

- **Powered by:** Upcoming `lotm.lua` (`LuaFormatOptions`, `LuaDiagnostic`, `LuaScriptWarning`, `format_lua`, `validate_lua`, and `lotm.ini.FormatOptions.format_scripts`).
- **Scope:**
  - Dedicated previewer and structured editor for standalone `.lua` scripts (`data/scripts/*.lua`) and inline `BeginScript ... EndScript` blocks inside `.ini`/`.inc` files.
  - Non-blocking `LuaScriptWarning` diagnostics surfaced in the Problems dock with line/column highlights and safe fallback formatting.
  - Preferences / Formatter controls exposing `LuaFormatOptions` (`expand_single_line_blocks`, `normalize_operator_spacing`, `format_scripts`).

---

## v0.6.0+ — Binary Asset Viewers

- **Powered by:** Future `lotm` binary format parsers (implemented after `lotm.lua`).
- **Scope:**
  - Pluggable `BasePreviewWidget` subclasses registered via `PreviewRegistry` with configurable byte caps:
    - Texture viewer for `.dds` (DXT1/DXT3/DXT5) and `.tga` with alpha-channel toggle and PNG export.
    - Map inspector for SAGE `.map` files (embedded preview bitmap, heightmap/minimap preview, metadata).
    - 3D model inspector for Westwood `.w3d` meshes, skeletons, and sub-object hierarchies.
