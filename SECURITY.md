# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.1.x` | Yes |

## Security Model

`lotm-forge` treats all user-opened `.big` archives (and upcoming `.ini`, `.inc`, `.str`, and `.lua` inputs) as **untrusted data**:

- **Archive Extraction Guards (`lotm.big`):** Enforces bounds validation, Zip-Slip path-traversal rejection, Windows reserved device name & Alternate Data Stream (ADS) blocking, symlink rejection, and Zip-Bomb amplification limits.
- **Zero-Disk Preview Memory Caps:** Reads only bounded byte prefixes into memory (`preview_max_text_bytes` and `preview_max_hex_bytes`), clamped to hard upper bounds in `SettingsStore`.
- **Concurrent Filesystem Safety (`WritePathGuard`):** Prevents overwriting currently open `.big` archives and rejects overlapping concurrent write destinations.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (such as path traversal, memory exhaustion, or arbitrary file overwrite).

Instead, report vulnerabilities privately via:

1. **GitHub Security Advisories** ("Report a vulnerability" under the repository's **Security** tab), or
2. Email directly to `blazej.chojnacki@outlook.com` with steps to reproduce and a minimal sample fixture if available.

You can expect an acknowledgment within 72 hours and coordinated disclosure once a fix is released.
