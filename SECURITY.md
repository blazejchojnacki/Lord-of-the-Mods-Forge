# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.4.x` | Yes |
| `0.3.x` | No |
| `0.2.x` | No |
| `0.1.x` | No |

## Security Model

`lotm-forge` treats all user-opened `.big` archives and `.ini`, `.inc`, `.str`, and `.lua` files as **untrusted data**:

- **Archive Extraction Guards (`lotm.big`):** Enforces bounds validation, Zip-Slip path-traversal rejection, Windows reserved device name & Alternate Data Stream (ADS) blocking, symlink rejection, and Zip-Bomb amplification limits.
- **INI / INC / STR Parse & Size Bounds (`lotm.ini` / `lotm.strings`):** Enforces hard pre-read and parser bounds (`MAX_INI_FILE_SIZE`, `MAX_INI_DEPTH`, and `MAX_STR_FILE_SIZE`), translating security rejections to `IniSecurityForgeError` and `StrSecurityForgeError` before allocating oversized buffers or deeply nested ASTs, and validates schema-aware drag-and-drop moves against `MAX_INI_DEPTH` and cross-tab MIME UUID isolation.
- **Zero-Disk Preview Memory Caps:** Reads only bounded byte prefixes into memory (`preview_max_text_bytes` and `preview_max_hex_bytes`), clamped to hard upper bounds in `SettingsStore`, and skips AST parsing on truncated `.ini`/`.inc`/`.str` previews.
- **Mod Workspace Scanning & Disk Preview Bounds (`lotm.workspace` / `core/workspace.py`):** Excludes symbolic links and Windows junctions (reparse points) during `build_workspace_folder_tree` directory traversal, skips internal staging directories and atomic temporary files, enforces path containment (`resolve_path` / `is_same_or_nested_path`) before opening or navigating workspace files, and reads bounded single-FD disk previews (`read_disk_preview`) honoring configured preview byte caps.
- **Concurrent Filesystem Safety (`WritePathGuard`):** Prevents overwriting currently open `.big` archives during packing, delta patching, or staged export, rejects overlapping concurrent file/directory writes (including atomic `.ini`/`.inc`/`.str` disk saves), and stages archive-backed edits in memory rather than mutating open `.big` files in place.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (such as path traversal, memory exhaustion, or arbitrary file overwrite).

Instead, report vulnerabilities privately via:

1. **GitHub Security Advisories** ("Report a vulnerability" under the repository's **Security** tab), or
2. Email directly to `blazej.chojnacki@outlook.com` with steps to reproduce and a minimal sample fixture if available.

You can expect an acknowledgment within 72 hours and coordinated disclosure once a fix is released.
