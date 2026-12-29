"""
@file src/lotm_forge/ui/views/overlay_tab.py
@brief Multi-archive BigOverlay workspace tab with override filters and load order.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QWidget,
)

from lotm_forge.core.overlay import OverlaySessionProtocol
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.workers.job_manager import JobManager

from .archive_tab import ArchiveTab
from .preview_registry import PreviewRegistry


class OverlayTab(ArchiveTab):
    """
    Workspace tab displaying a resolved SAGE `BigOverlay` virtual file tree.

    Extends `ArchiveTab` with Source Archive and Overrides columns, a compact
    overlay filter bar (Overridden Only toggle, Source Archive dropdown, and
    Load Order button), and source-archive context menu actions.

    Parameters
    ----------
    session : OverlaySessionProtocol
        Opened `BigOverlay` session backing this workspace tab.
    tree_root : TreeNode
        Pre-built virtual directory/file tree for `session`.
    job_manager : JobManager
        Shared application worker manager used to schedule preview reads.
    preview_registry : PreviewRegistry | None, default=None
        Extension-based preview viewer registry.
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    load_order_requested : Signal()
        Emitted when the user clicks "Load Order..." to inspect or reorder.
    open_source_archive_requested : Signal(object)
        Emitted with `pathlib.Path` when opening an entry's winning `.big` file.
    """

    load_order_requested = Signal()
    open_source_archive_requested = Signal(object)

    def __init__(
        self,
        session: OverlaySessionProtocol,
        tree_root: TreeNode,
        job_manager: JobManager,
        *,
        preview_registry: PreviewRegistry | None = None,
        parent: QWidget | None = None,
    ) -> None:
        self._overlay_session = session
        super().__init__(
            session,
            tree_root,
            job_manager,
            preview_registry=preview_registry,
            show_overlay_columns=True,
            parent=parent,
        )
        self._build_overlay_bar()
        self._refresh_overlay_bar()

    @property
    def overlay_session(self) -> OverlaySessionProtocol:
        """Overlay session bound to this tab."""
        return self._overlay_session

    @property
    def overridden_only_checkbox(self) -> QCheckBox:
        """Checkbox filtering the tree to overridden entries only."""
        return self._overridden_only_cb

    @property
    def source_filter_combo(self) -> QComboBox:
        """Dropdown filtering visible entries by winning source archive."""
        return self._source_combo

    @property
    def load_order_button(self) -> QPushButton:
        """Button opening the Load Order inspector/reorder dialog."""
        return self._load_order_btn

    @property
    def overlay_summary_text(self) -> str:
        """Summary text displayed in the overlay header strip."""
        return self._summary_label.text()

    def _clear_filters(self) -> None:
        """Clear search, overridden-only, and source-archive overlay filters."""
        super()._clear_filters()
        if self._overridden_only_cb.isChecked():
            self._overridden_only_cb.setChecked(False)
        if self._source_combo.currentIndex() != 0:
            self._source_combo.setCurrentIndex(0)

    @property
    def tab_tooltip(self) -> str:
        """Detailed tooltip listing the overlay's source folder and load order."""
        lines: list[str] = []
        if self._overlay_session.source_dir is not None:
            lines.append(f"Directory: {self._overlay_session.source_dir}")
        mounted = self._overlay_session.mounted_archives
        if not mounted:
            lines.append("No .big archives mounted.")
        else:
            lines.append("Load order (last wins):")
            for idx, archive_path in enumerate(mounted, start=1):
                lines.append(f"  {idx}. {archive_path.name}")
        return "\n".join(lines)

    def replace_overlay_session(
        self,
        session: OverlaySessionProtocol,
        tree_root: TreeNode,
    ) -> None:
        """
        Replace the active overlay session and refresh the tree and filter bar.

        Parameters
        ----------
        session : OverlaySessionProtocol
            Newly opened overlay session reflecting an updated load order.
        tree_root : TreeNode
            Pre-built tree matching `session`.
        """
        self._overlay_session = session
        self.replace_session_and_tree(session, tree_root)
        self._refresh_overlay_bar()

    def build_context_menu(self, node: TreeNode | None) -> QMenu:
        """Build the tree context menu with overlay source-archive actions."""
        menu = super().build_context_menu(node)
        if (
            node is not None
            and not node.is_dir
            and node.entry is not None
            and node.entry.source_archive is not None
        ):
            source_path = node.entry.source_archive
            menu.addSeparator()
            open_src_action = menu.addAction(
                f"Open Source Archive ({source_path.name})",
            )
            open_src_action.triggered.connect(
                lambda _checked=False, target=source_path: (
                    self.open_source_archive_requested.emit(target)
                ),
            )
            copy_src_action = menu.addAction("Copy Source Archive Path")
            copy_src_action.triggered.connect(
                lambda _checked=False, sp=str(source_path): self._copy_path(sp),
            )
        return menu

    def _build_overlay_bar(self) -> None:
        """Insert the compact overlay summary and filter bar above the splitter."""
        bar = QFrame(self)
        bar.setObjectName("overlayInfoBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(10)

        self._summary_label = QLabel(bar)
        self._summary_label.setObjectName("overlaySummaryLabel")

        self._overridden_only_cb = QCheckBox("Overridden only", bar)
        self._overridden_only_cb.toggled.connect(self._on_overridden_only_toggled)

        source_label = QLabel("Source:", bar)
        self._source_combo = QComboBox(bar)
        self._source_combo.setMinimumWidth(160)
        self._source_combo.currentIndexChanged.connect(self._on_source_filter_changed)

        self._load_order_btn = QPushButton("Load Order...", bar)
        self._load_order_btn.setToolTip(
            "Inspect or reorder the mounted .big archives in this overlay",
        )
        self._load_order_btn.clicked.connect(self.load_order_requested.emit)

        layout.addWidget(self._summary_label, stretch=1)
        layout.addWidget(self._overridden_only_cb)
        layout.addWidget(source_label)
        layout.addWidget(self._source_combo)
        layout.addWidget(self._load_order_btn)

        self._root_layout.insertWidget(0, bar)

    def _refresh_overlay_bar(self) -> None:
        """Synchronize the summary label and Source Archive dropdown with session."""
        mounted = self._overlay_session.mounted_archives
        count = len(mounted)
        if count == 0:
            self._summary_label.setText("Empty overlay — 0 .big archives mounted")
        elif count == 1:
            self._summary_label.setText(
                f"1 archive mounted: {mounted[0].name}",
            )
        else:
            self._summary_label.setText(
                f"{count} archives mounted (last wins: {mounted[-1].name})",
            )

        self._source_combo.blockSignals(True)
        self._source_combo.clear()
        self._source_combo.addItem("All Archives", "")
        seen_names: set[str] = set()
        for archive_path in mounted:
            key = archive_path.name.lower()
            if key not in seen_names:
                seen_names.add(key)
                self._source_combo.addItem(archive_path.name, archive_path.name)
        self._source_combo.setCurrentIndex(0)
        self._source_combo.blockSignals(False)
        self.proxy_model.set_source_archive_filter("")

    @Slot(bool)
    def _on_overridden_only_toggled(self, checked: bool) -> None:
        """Apply the Overridden Only filter toggle and expand small results."""
        self.proxy_model.set_overridden_only(checked)
        if checked:
            self._expand_all_safe()

    @Slot(int)
    def _on_source_filter_changed(self, _index: int) -> None:
        """Apply the Source Archive combo filter and expand small results."""
        raw = self._source_combo.currentData()
        archive_name = str(raw) if isinstance(raw, str) else ""
        self.proxy_model.set_source_archive_filter(archive_name)
        if archive_name:
            self._expand_all_safe()


__all__ = ["OverlayTab"]
