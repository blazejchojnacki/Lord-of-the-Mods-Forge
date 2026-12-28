# Lord of the Mods Forge — Roadmap

Architectural and feature roadmap for **Lord of the Mods Forge (`lotm-forge`)**, anchored to public APIs in [`lord-of-the-mods` (`lotm`)](https://github.com/blazejchojnacki/Lord-of-the-Mods).

## Guiding Architectural Invariants

Every upcoming milestone preserves the three-layer architecture established in v0.1.0:

1. **`src/lotm_forge/core/` (Pure Python, zero Qt imports):** Protocol-based facades over public `lotm` packages (`lotm.big`, `lotm.ini`, `lotm.strings`, `lotm.pipeline`, `lotm.workspace`, and `lotm.lua`), frozen `slots=True` snapshots, `ForgeError` translation, `core/paths.py`, and `WritePathGuard` multi-path lease safety.
2. **`src/lotm_forge/workers/` (Qt concurrency boundary):** All native `lotm` I/O, diffing, parsing, formatting, indexing, and repacking run inside `BaseJob` subclasses via `JobManager` with `_SessionLease` handle protection, `JobCategory` (`USER` vs. `BACKGROUND`), `CancelToken`, and throttled progress.
3. **`src/lotm_forge/ui/` (PySide6 Widgets shell):** Thin `MainWindow` shell delegating workflows to dedicated `ui/controllers/` classes, virtualized `QAbstractItemModel` / `QSortFilterProxyModel` views verified with `qtmodeltester`, pluggable `BasePreviewWidget` viewers in `PreviewRegistry`, and dual-theme legibility (dark QSS + default Fusion light).

---

## v0.1.0 — BIG4 Archive Workbench (Baseline)

- **Powered by:** `lotm.big` (`BigArchive`, `pack`).
- **Delivered:** Multi-tab `.big` explorer, virtualized recursive search/sort tree, zero-disk `TextPreviewWidget` and `HexPreviewWidget`, atomic single-entry extraction, full/filtered extraction, directory packing with inline validation and overwrite confirmation, `WritePathGuard`, compact `JobStatusStrip` + expandable `TasksDock`, `PreferencesDialog`, and Nuitka Windows standalone packaging.

---

## v0.2.0 — Multi-Archive Workflows (`BigOverlay` & `BigDiff`) (Delivered)

- **Powered by:** `lotm.big` (`BigOverlay`, `BigOverlayEntry`, `BigDiff`, `BigDiffResult`, `BigOverwriteEntry`, `find_overwrites`, and `safe_mode` transactional extraction in `lotm == 0.7.0`).
- **Delivered:**
  - `BigOverlaySession`, `OpenOverlayJob`, 6-column `ArchiveTreeModel` (**Source Archive** and **Overrides** columns + **Overridden only** / **Source** filters), `OverlayConfigDialog`, `OverlayTab` (with in-place load-order reload and source-archive quick open), and `OverlayController`.
  - `BigDiffService`, multi-session `JobManager` leases, `CompareArchivesJob`/`ReadDiffPreviewJob`/`CreatePatchJob`, `DiffTableModel`/`DiffFilterProxyModel`, `CompareArchivesDialog`, `DiffTab` (**Side-by-Side** + **Unified Diff** preview, version extraction, and one-click **Export Delta Patch (.big)...**), and `DiffController`.
  - Atomic multi-path `WritePathGuard` leases, `CheckOverwritesJob` preflight with expandable `OverwriteConflictDialog` (highlighting directory collisions), and `safe_extraction` transactional staging/rollback (enabled by default, configurable in `PreferencesDialog`).

---

## v0.3.0 — Structured INI / INC / STR Workbench (Delivered)

- **Powered by:** `lotm == 0.8.0` across `lotm.big` (`BigEntryNotFoundError`, `BigCancelledError`, `BigDiffModifiedEntry`, bounded `read_entry(..., max_bytes=...)`, native `BigOverlay.resolve_all()` / `find_overwrites()` / `extract_all(..., safe_mode=...)`), `lotm.ini` (`ConstructFile`, `ConstructLevel` with `property`/`delimiter`/`has_equals`/`args`/`expects_equals`/`expected_arity`/`source_line`/`source_end_line`, `Arity`, `ScriptNode`, `IncludeNode`, `DefineNode`, `StatementNode`, `CommentNode`, `DelimiterGroup.can_nest()`/`allowed_children()`, `IniFormatOptions`, `IniDiagnostic`, `ConstructFile.validate()`/`repair()`/`move_to()`, `parse_ini`, `format_ini`, `IniError` hierarchy), `lotm.strings` (`StrDocument`, `StrEntry`, `StrFormatOptions`, `parse_str`, `format_str`, `StrError` hierarchy), and `lotm.pipeline` (`ArchiveEditor` streaming `save()` and `save_patch()`).
- **Core (`core/`):**
  - Native `lotm.big` v0.8.0 parity across `core/errors.py`, `core/session.py`, `core/overlay.py`, and `core/diff.py` (removing Python-side overlay staging and string-based missing-entry heuristics).
  - Domain-specific `IniError` (`IniParseForgeError`, `IniSecurityForgeError`, `IniIOError`, `IniValidationError`) and `StrDocumentError` (`StrParseForgeError`, `StrSecurityForgeError`, `StrIOError`, `StrValidationError`) hierarchies in `core/errors.py`.
  - Pure-Python `IniSchemaValidator` (`core/ini_schema.py`), `IniDocumentSession` (`core/ini_document.py`), and `StrDocumentSession` (`core/str_document.py`) facades over disk files or zero-copy `BigArchive` / `BigOverlay` entries, preserving detected `source_encoding` and `line_ending` (`\r\n` / `\n`) with explicit UTF-8 fallback warnings when legacy codecs (e.g., `cp1252`) cannot represent edits.
  - Per-workspace thread-safe `StagedPatchStore` and `export_staged_archive` (`core/pipeline.py`) wrapping short-lived `lotm.pipeline.ArchiveEditor` sessions for constant-memory full rebuilds (`save()`) or standalone delta patches (`save_patch()`).
  - Note on `StableVector` memory hygiene: `lotm.ini` and `lotm.strings` retain retired nodes until the owning `ConstructFile` / `StrDocument` is garbage-collected; explicit **Revert** and **Save** operations reconstruct a fresh document handle via `reload_from_bytes()` while `NodePath` / row-indexed undo commands remain valid across reloads.
- **Workers (`workers/`):**
  - Off-thread preview preparation (`prepare_fn`) on `ReadPreviewJob` and `ReadDiffPreviewJob`, plus `OpenIniDocumentJob`, `OpenStrDocumentJob`, `FormatIniJob`, `FormatStrJob`, `SaveDocumentJob`, and `ExportStagedPatchJob` in `workers/ini_jobs.py` (passing immutable bytes/snapshots across threads to avoid races on lock-free C++ ASTs).
- **UI (`ui/`):**
  - High-priority `IniPreviewWidget` and `StrPreviewWidget` registered in `PreviewRegistry` (`priority=10`, `supports_text_diff=True`, `uses_text_limit=True`, superseding generic `TextPreviewWidget` on `.ini`, `.inc`, `.str` while preserving `DiffTab` Unified Diff and Side-by-Side Sync Scroll), paired with dual-theme `SageIniHighlighter`.
  - **Structured Block & Localization Workbenches:** `IniAstModel` / `IniAstFilterProxyModel` (`IniEditorTab`) backed by pure-Python `IniTreeItem` nodes with schema-validated drag-and-drop (incorporating `.inc` `start_level`, `ScriptNode` depth, `DelimiterGroup.can_nest()`, non-stackable optional wrappers, `MAX_INI_DEPTH = 16`, and cross-tab MIME UUID isolation), context-sensitive inspector, live formatted preview, and `IniDiagnostic` / `repair()` bar; plus virtualized `StrTableModel` / `StrFilterProxyModel` (`StrEditorTab`) preserving top-level comments and flagging duplicate keys.
  - **Staged Archive Editing UX:** Pressing `Ctrl+S` on an archive- or overlay-backed editor tab stages serialized bytes into that workspace's `StagedPatchStore` (surfacing a `#stagedChangesBar` with **Export Patch (.big)...** / **Discard Staged** on `ArchiveTab` / `OverlayTab`) instead of mutating open `.big` files; `Ctrl+Shift+S` exports a standalone copy on disk.
  - **Command History & Workspace Lifecycle:** `WorkspaceTabProtocol` unifying all five tab types, `QUndoGroup` syncing per-tab `QUndoStack` with **Edit -> Undo** (`Ctrl+Z`), **Edit -> Redo** (`Ctrl+Y`, `Ctrl+Shift+Z`), **Edit -> Revert** (`Ctrl+Shift+R`), **Edit -> Format Document** (`Ctrl+Shift+F`), **File -> Open Config File...** (`Ctrl+Alt+O`), **File -> Open Recent Config**, `FormatOptionsDialog`, `ExportStagedPatchDialog`, CLI & drag-and-drop `.ini`/`.inc`/`.str` support, and ordered close confirmation (dirty editors -> unexported staged changes -> active jobs).

---

## v0.4.0 — Workspace Intelligence & Cross-File Diagnostics (In Progress)

- **Powered by:** `lotm == 0.10.0` `lotm.workspace` (`WorkspaceSource`, `WorkspaceIndex`, `PreprocessorIndex`, `index_workspace`, `trace_construct_usage`, `trace_str_usage`, `analyze_workspace`, `WorkspaceDiagnosticReport`).
- **Core & Workers:**
  - `WorkspaceIndexService` and background `IndexWorkspaceJob` / `AnalyzeWorkspaceJob` / `TraceUsageJob` supporting disk mod roots, single `.big` archives, and `BigOverlay` load-order stacks.
- **UI (`ui/`):**
  - Dockable **Problems / Diagnostics** panel grouping parse errors, unresolved `#include`s, orphan constructs/includes/strings, missing construct/`.str` references, SAGE incremental-patching duplicate chains (`DuplicateConstructDiagnostic` showing effective merged properties and overrides), and overlay shadowing.
  - **Find All References** panel and click-to-jump navigation from diagnostics or `#include` / `#define` nodes directly into the corresponding file and AST block.

---

## v0.5.0 — SAGE Lua Workbench

- **Powered by:** `lotm.lua` (available in `lotm == 0.10.0`: `LuaFormatOptions`, `LuaLintOptions`, `LuaScriptWarning`, `LuaInspectionReport`, `format_lua`, `validate_lua`, `lint_lua`, and `lotm.ini.IniFormatOptions.format_scripts`).
- **Scope:**
  - Dedicated previewer and structured editor for standalone `.lua` scripts (`data/scripts/*.lua`) and inline `BeginScript ... EndScript` blocks inside `.ini`/`.inc` files.
  - Non-blocking `LuaScriptWarning` diagnostics surfaced in the Problems dock with line/column highlights and safe fallback formatting.
  - Preferences / Formatter controls exposing `LuaFormatOptions` (`expand_single_line_blocks`, `normalize_operator_spacing`, `format_scripts`).

---

## v0.6.0+ — Binary Asset Viewers

- **Powered by:** Future `lotm` binary format parsers (planned after the `lotm.lua` workbench track).
- **Scope:**
  - Pluggable `BasePreviewWidget` subclasses registered via `PreviewRegistry` with configurable byte caps:
    - Texture viewer for `.dds` (DXT1/DXT3/DXT5) and `.tga` with alpha-channel toggle and PNG export.
    - Map inspector for SAGE `.map` files (embedded preview bitmap, heightmap/minimap preview, metadata).
    - 3D model inspector for Westwood `.w3d` meshes, skeletons, and sub-object hierarchies.
