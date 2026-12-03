"""
@file packaging/entry_point.py
@brief Thin Nuitka entry-point script launching Lord of the Mods Forge.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from lotm_forge.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
