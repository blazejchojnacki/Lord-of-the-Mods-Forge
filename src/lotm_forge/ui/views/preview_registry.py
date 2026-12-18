"""
@file src/lotm_forge/ui/views/preview_registry.py
@brief Extension-based registry and base widget contract for entry previews.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QScrollBar, QWidget

from lotm_forge.core.session import ArchiveEntryInfo, PreviewPayload

type PreviewPrepareFn = Callable[[ArchiveEntryInfo, PreviewPayload], object]


class BasePreviewWidget(QWidget):
    """
    Base Qt widget implemented by all pluggable archive entry preview viewers.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    open_in_editor_requested : Signal(object)
        Optional signal emitted with an `ArchiveEntryInfo` when the viewer's
        'Open in Editor...' action is triggered.

    Notes
    -----
    Using a concrete `QWidget` base class avoids PySide6 `Shiboken.ObjectType`
    metaclass conflicts while keeping viewers strictly typed for `ArchiveTab`.
    """

    open_in_editor_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

    def display_payload(
        self,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
    ) -> None:
        """
        Render a loaded entry preview payload in the widget.

        Parameters
        ----------
        entry : ArchiveEntryInfo
            Metadata for the selected virtual archive entry.
        payload : PreviewPayload
            Memory-capped byte payload read from the archive session.
        """
        raise NotImplementedError(
            "Subclasses of BasePreviewWidget must implement display_payload().",
        )

    def display_prepared(
        self,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
        prepared: object | None,
    ) -> None:
        """
        Render a preview payload using optional off-thread prepared data.

        Parameters
        ----------
        entry : ArchiveEntryInfo
            Metadata for the selected virtual archive entry.
        payload : PreviewPayload
            Memory-capped byte payload read from the archive session.
        prepared : object | None
            Optional viewer-specific snapshot computed off the UI thread.
        """
        self.display_payload(entry, payload)

    def vertical_scroll_bar(self) -> QScrollBar | None:
        """
        Return the primary scrollable text viewport's vertical scrollbar, if any.

        Returns
        -------
        QScrollBar | None
            Vertical scrollbar for synchronized diff scrolling, or ``None``.
        """
        return None

    def set_theme(self, theme: str) -> None:
        """
        Update theme-sensitive viewer styling (e.g., syntax highlighters).

        Parameters
        ----------
        theme : str
            Theme name (``"dark"`` or ``"light"``).
        """

    def set_open_in_editor_visible(self, visible: bool) -> None:
        """
        Toggle visibility of any viewer-provided 'Open in Editor...' action.

        Parameters
        ----------
        visible : bool
            Whether the 'Open in Editor...' button should be shown.
        """

    def clear_preview(self) -> None:
        """Reset the viewer to an empty state."""
        raise NotImplementedError(
            "Subclasses of BasePreviewWidget must implement clear_preview().",
        )


type PreviewFactory = Callable[[QWidget | None], BasePreviewWidget]


def normalize_extension(ext: str) -> str:
    """
    Normalize a file extension to lowercase with a leading dot.

    Parameters
    ----------
    ext : str
        Extension string with or without a leading dot (e.g., ``"INI"``, ``".ini"``).

    Returns
    -------
    str
        Normalized extension (e.g., ``".ini"``), or ``""`` when empty/whitespace.

    Examples
    --------
    >>> normalize_extension("INI")
    '.ini'
    """
    cleaned = ext.strip().lower()
    if not cleaned:
        return ""
    if not cleaned.startswith("."):
        return f".{cleaned}"
    return "" if cleaned == "." else cleaned


@dataclass(frozen=True, slots=True)
class PreviewRegistration:
    """
    Descriptor binding file extensions to a preview widget factory and byte cap.

    Attributes
    ----------
    viewer_id : str
        Stable unique key used to cache viewer widget instances per tab.
    display_name : str
        Human-readable viewer label (e.g., ``"Text Viewer"``, ``"Hex Viewer"``).
    extensions : frozenset[str]
        Normalized lowercase extensions handled by this viewer. Empty for
        fallback-only viewers.
    max_bytes : int
        Maximum byte prefix requested from `ArchiveSessionProtocol.read_preview`.
    factory : PreviewFactory
        Callable instantiating a `BasePreviewWidget` given an optional parent.
    priority : int, default=0
        Tie-breaking priority when multiple viewers match the same extension;
        higher values win (allowing future specialized viewers like an INI AST
        editor to supersede the generic text viewer cleanly).
    supports_text_diff : bool, default=False
        Whether `DiffTab` may render unified text diffs for entries handled by
        this viewer.
    uses_text_limit : bool, default=False
        Whether `MainWindow` updates this viewer's `max_bytes` when the user
        changes the text preview memory cap in Preferences.
    prepare_preview : PreviewPrepareFn | None, default=None
        Optional pure-Python callable executed off the UI thread by preview
        workers to pre-parse structured viewer snapshots.
    """

    viewer_id: str
    display_name: str
    extensions: frozenset[str]
    max_bytes: int
    factory: PreviewFactory
    priority: int = 0
    supports_text_diff: bool = False
    uses_text_limit: bool = False
    prepare_preview: PreviewPrepareFn | None = None

    def __post_init__(self) -> None:
        if not self.viewer_id.strip():
            raise ValueError("viewer_id must be a non-empty string.")
        if self.max_bytes < 0:
            raise ValueError("max_bytes must be non-negative.")


class PreviewRegistry:
    """
    Maps file extensions to registered preview viewers with a required fallback.

    Parameters
    ----------
    fallback : PreviewRegistration
        Viewer registration returned when no extension-specific viewer matches.
    """

    def __init__(self, fallback: PreviewRegistration) -> None:
        self._fallback = fallback
        self._by_id: dict[str, PreviewRegistration] = {fallback.viewer_id: fallback}
        self._ext_map: dict[str, list[PreviewRegistration]] = {}

    @property
    def fallback(self) -> PreviewRegistration:
        """Default viewer registration used for unrecognized extensions."""
        return self._fallback

    def set_fallback(self, registration: PreviewRegistration) -> None:
        """
        Replace the fallback viewer registration.

        Parameters
        ----------
        registration : PreviewRegistration
            New fallback registration.
        """
        self._fallback = registration
        self._by_id[registration.viewer_id] = registration

    def register(self, registration: PreviewRegistration) -> None:
        """
        Register a preview viewer for all extensions declared on `registration`.

        Parameters
        ----------
        registration : PreviewRegistration
            Viewer registration to add or replace by `viewer_id`.
        """
        if registration.viewer_id in self._by_id:
            self.unregister(registration.viewer_id)

        self._by_id[registration.viewer_id] = registration
        for raw_ext in registration.extensions:
            ext = normalize_extension(raw_ext)
            if not ext:
                continue
            bucket = self._ext_map.setdefault(ext, [])
            bucket.append(registration)
            bucket.sort(key=lambda item: item.priority, reverse=True)

    def unregister(self, viewer_id: str) -> bool:
        """
        Remove a previously registered non-fallback viewer by its `viewer_id`.

        Parameters
        ----------
        viewer_id : str
            Identifier of the viewer to remove.

        Returns
        -------
        bool
            ``True`` if a viewer was removed, ``False`` otherwise.

        Raises
        ------
        ValueError
            If `viewer_id` matches the active fallback registration.
        """
        if viewer_id == self._fallback.viewer_id:
            raise ValueError("Cannot unregister the active fallback preview viewer.")
        if viewer_id not in self._by_id:
            return False

        del self._by_id[viewer_id]
        empty_exts: list[str] = []
        for ext, bucket in self._ext_map.items():
            remaining = [reg for reg in bucket if reg.viewer_id != viewer_id]
            if remaining:
                self._ext_map[ext] = remaining
            else:
                empty_exts.append(ext)
        for ext in empty_exts:
            del self._ext_map[ext]
        return True

    def resolve(self, extension: str) -> PreviewRegistration:
        """
        Select the highest-priority viewer registration for `extension`.

        Parameters
        ----------
        extension : str
            Entry file extension (with or without leading dot, any case).

        Returns
        -------
        PreviewRegistration
            Best matching viewer registration, or `fallback` when none match.
        """
        ext = normalize_extension(extension)
        if not ext:
            return self._fallback
        candidates = self._ext_map.get(ext)
        if not candidates:
            return self._fallback
        return candidates[0]

    def registered_viewers(self) -> list[PreviewRegistration]:
        """
        Return all currently registered viewers including the fallback.

        Returns
        -------
        list[PreviewRegistration]
            Snapshot list of registered viewer descriptors.
        """
        return list(self._by_id.values())


__all__ = [
    "BasePreviewWidget",
    "PreviewFactory",
    "PreviewPrepareFn",
    "PreviewRegistration",
    "PreviewRegistry",
    "normalize_extension",
]
