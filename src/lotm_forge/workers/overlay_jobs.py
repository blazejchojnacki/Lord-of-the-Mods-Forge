"""
@file src/lotm_forge/workers/overlay_jobs.py
@brief Background QRunnable jobs for opening and resolving BigOverlay workspaces.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from lotm_forge.core.overlay import BigOverlaySession, OverlaySessionProtocol
from lotm_forge.core.session import ArchiveEntryInfo
from lotm_forge.core.tree_builder import TreeNode, build_archive_tree

from .job_manager import BaseJob

type OverlaySource = Path | tuple[Path, ...]


class OverlayFactory(Protocol):
    """
    Callable protocol constructing an `OverlaySessionProtocol` from a directory
    path or an ordered tuple of archive paths.
    """

    def __call__(self, source: OverlaySource) -> OverlaySessionProtocol:
        """Open a `BigOverlay` session from `source`."""
        ...


def default_open_overlay(source: OverlaySource) -> BigOverlaySession:
    """
    Open a `BigOverlaySession` from a directory path or explicit archive sequence.

    Parameters
    ----------
    source : OverlaySource
        Directory path (alphabetical SAGE load order) or tuple of `.big` paths.

    Returns
    -------
    BigOverlaySession
        Opened overlay session handle.
    """
    if isinstance(source, Path):
        return BigOverlaySession.from_directory(source)
    return BigOverlaySession.from_archives(source)


@dataclass(frozen=True, slots=True)
class OpenOverlayResult:
    """
    Result emitted by `OpenOverlayJob` once an overlay and its tree are loaded.

    Attributes
    ----------
    session : OverlaySessionProtocol
        Opened overlay session ready to attach to an `OverlayTab`.
    entries : list[ArchiveEntryInfo]
        Flat list of all effective winning entries with override metadata.
    tree_root : TreeNode
        Pre-built hierarchical folder/file tree for `ArchiveTreeModel`.
    """

    session: OverlaySessionProtocol
    entries: list[ArchiveEntryInfo]
    tree_root: TreeNode


class OpenOverlayJob(BaseJob):
    """
    Background job mounting a SAGE `.big` overlay and building its virtual tree.

    Parameters
    ----------
    source : str | os.PathLike[str] | Sequence[str | os.PathLike[str]]
        Directory path (mounted alphabetically) or ordered sequence of `.big` files.
    overlay_factory : OverlayFactory | None, default=None
        Optional overlay session constructor override for dependency injection.
    """

    def __init__(
        self,
        source: str | os.PathLike[str] | Sequence[str | os.PathLike[str]],
        *,
        overlay_factory: OverlayFactory | None = None,
    ) -> None:
        if isinstance(source, (str, os.PathLike)):
            self._source: OverlaySource = Path(source)
            desc = f"open overlay '{self._source.name}'"
        else:
            self._source = tuple(Path(item) for item in source)
            desc = f"open overlay ({len(self._source)} archives)"
        self._overlay_factory: OverlayFactory = (
            overlay_factory if overlay_factory is not None else default_open_overlay
        )
        super().__init__(desc)

    @property
    def source(self) -> OverlaySource:
        """Directory path or ordered tuple of archive paths targeted by this job."""
        return self._source

    def execute(self) -> OpenOverlayResult:
        """Mount the overlay, collect effective entries, and build the virtual tree."""
        session = self._overlay_factory(self._source)
        try:
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            entries = session.get_entries()
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            tree_root = build_archive_tree(entries)
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        except BaseException:
            session.close()
            raise
        return OpenOverlayResult(
            session=session,
            entries=entries,
            tree_root=tree_root,
        )


__all__ = [
    "OpenOverlayJob",
    "OpenOverlayResult",
    "OverlayFactory",
    "OverlaySource",
    "default_open_overlay",
]
