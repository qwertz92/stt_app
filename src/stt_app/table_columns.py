"""Content-aware, user-adjustable data tables with independently saved layouts."""

from __future__ import annotations

from collections.abc import Callable

import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets

from .benchmark_ui_state import BenchmarkUIStateStore


def table_cell_padding(table: QtWidgets.QTableWidget) -> int:
    """Budget for both Windows text insets, a grid line and rounding."""
    margin = table.style().pixelMetric(QtWidgets.QStyle.PM_FocusFrameHMargin)
    return 2 * max(9, margin + 1) + 2


class ColumnLayout(QtCore.QObject):
    """An arrangement template. Open views only publish here, never follow it."""

    def __init__(
        self,
        identities: tuple[str, ...],
        store: BenchmarkUIStateStore,
        parent: QtCore.QObject,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._identities = identities
        self.widths, self.order = self._store.columns(self._identities)
        self._save_pending = False
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self._save)
        QtWidgets.QApplication.instance().aboutToQuit.connect(self.flush)

    def update(self, widths: dict[int, int], order: list[int]) -> None:
        self.widths = widths.copy()
        self.order = order.copy()
        self._save_pending = True
        self._save_timer.start()

    def flush(self) -> None:
        # Qt can destroy the timer before a results panel's last hide event.
        if shiboken6.isValid(self._save_timer):
            self._save_timer.stop()
        if self._save_pending:
            self._save()

    def _save(self) -> None:
        if self.widths or self.order:
            saved = self._store.save_columns(self._identities, self.widths, self.order)
        else:
            saved = self._store.clear_columns()
        self._save_pending = not saved

    def reset(self) -> None:
        self.widths.clear()
        self.order.clear()
        self._save_pending = True
        self.flush()


class TableColumns(QtCore.QObject):
    """Fit untouched columns, keeping user widths by logical column across moves."""

    def __init__(
        self,
        table: QtWidgets.QTableWidget,
        *,
        layout: str | ColumnLayout,
        fill: int | None = None,
        fixed_first: int | None = None,
        minimums: Callable[[], dict[int, int]] | None = None,
    ) -> None:
        super().__init__(table)
        self.table = table
        self.header = header = table.horizontalHeader()
        self.fill = fill
        self.fixed_first = fixed_first
        self.minimums = minimums
        self.defaults: dict[int, int] = {}
        self._default_order = self._order()
        if isinstance(layout, str):
            labels = tuple(
                table.horizontalHeaderItem(i).text() for i in range(header.count())
            )
            layout = ColumnLayout(
                labels, BenchmarkUIStateStore(column_key=layout), self
            )
        self.layout = layout
        self.widths = layout.widths.copy()
        self._arranging = False
        header.setStretchLastSection(False)
        header.setSectionsMovable(True)
        table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self._restore_order(layout.order or self._default_order)
        header.sectionResized.connect(self._resized)
        header.sectionMoved.connect(self._moved)
        header.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(self._menu_at)
        keys = [QtGui.QKeySequence("Ctrl+Shift+F10")]
        # Leave the standard shortcut to tables with their own row menu.
        if table.contextMenuPolicy() == QtCore.Qt.DefaultContextMenu:
            keys.append(QtGui.QKeySequence("Shift+F10"))
        shortcut = QtGui.QShortcut(table)
        shortcut.setKeys(keys)
        shortcut.setContext(QtCore.Qt.WidgetShortcut)
        shortcut.activated.connect(self._keyboard_menu)
        table.installEventFilter(self)
        table.viewport().installEventFilter(self)
        self.fit()

    def _order(self) -> list[int]:
        return [self.header.logicalIndex(i) for i in range(self.header.count())]

    def _restore_order(self, order: list[int]) -> None:
        if self.fixed_first is not None and order[0] != self.fixed_first:
            order = [self.fixed_first, *(i for i in order if i != self.fixed_first)]
        self._arranging = True
        try:
            for visual, logical in enumerate(order):
                self.header.moveSection(self.header.visualIndex(logical), visual)
        finally:
            self._arranging = False

    def fit(self, *, grow_only: bool = False) -> None:
        """Measure on population and after polish. Never persist automatic sizes."""
        header = self.header
        minimums = self.minimums() if self.minimums else {}
        self._arranging = True
        try:
            for column in range(header.count()):
                if column == self.fixed_first:
                    continue
                width = self.widths.get(column)
                if width is None:
                    if column == self.fill:
                        continue
                    width = self.defaults.get(column)
                    if width is None:
                        width = self.table.sizeHintForColumn(column)
                        if self.fill is not None:
                            # Native Windows delegates can use a larger text
                            # inset than sizeHintForColumn includes.
                            inset = (
                                self.table.style().pixelMetric(
                                    QtWidgets.QStyle.PM_FocusFrameHMargin
                                )
                                + 1
                            )
                            width += (
                                table_cell_padding(self.table)
                                - 2 * inset
                                - int(self.table.showGrid())
                            )
                    width = max(
                        width,
                        header.sectionSizeFromContents(column).width(),
                        minimums.get(column, 0),
                    )
                    if grow_only:
                        width = max(width, header.sectionSize(column))
                header.resizeSection(column, width)
        finally:
            self._arranging = False
        self._fill_remaining()

    def _fill_remaining(self) -> None:
        # Stretch mode disables dragging. Instead give spare space to the
        # logical text column until the user chooses its width explicitly.
        column = self.fill
        if column is None or column in self.widths or self._arranging:
            return
        header = self.header
        other = header.length() - header.sectionSize(column)
        width = max(
            header.sectionSizeHint(column), self.table.viewport().width() - other
        )
        self._arranging = True
        try:
            header.resizeSection(column, width)
        finally:
            self._arranging = False

    def eventFilter(self, watched, event) -> bool:
        # PySide may deliver a final child event after clearing the Python wrapper.
        if not hasattr(self, "table") or not shiboken6.isValid(self.table):
            return False
        if watched is self.table:
            if event.type() == QtCore.QEvent.Show:
                self.fit()
            elif event.type() == QtCore.QEvent.Hide and not event.spontaneous():
                self.layout.flush()
        elif event.type() == QtCore.QEvent.Resize:
            self._fill_remaining()
        return False

    def _resized(self, column: int, _old: int, width: int) -> None:
        if self._arranging or column == self.fixed_first or width <= 0:
            return
        self.widths[column] = width
        self._fill_remaining()
        self.layout.update(self.widths, self._order())

    def _moved(self) -> None:
        if self._arranging:
            return
        if self.fixed_first is not None and self.header.visualIndex(self.fixed_first):
            self._restore_order(self._order())
        self.layout.update(self.widths, self._order())

    def _reset(self) -> None:
        self.widths.clear()
        self._restore_order(self._default_order)
        self.fit()
        self.layout.reset()

    def _automatic_width(self, column: int) -> None:
        self.widths.pop(column, None)
        self.fit()
        self.layout.update(self.widths, self._order())

    def _keyboard_menu(self) -> None:
        # Even with no rows, every header must be reachable by keyboard.
        menu = QtWidgets.QMenu(self.header)
        for column in self._order():
            if column != self.fixed_first:
                label = self.table.horizontalHeaderItem(column).text()
                self._add_actions(menu.addMenu(label), column)
        self._popup(menu, QtCore.QPoint(0, self.header.height()))

    def _menu_at(self, pos: QtCore.QPoint) -> None:
        column = self.header.logicalIndexAt(pos)
        menu = QtWidgets.QMenu(self.header)
        if column >= 0 and column != self.fixed_first:
            menu.addSection(self.table.horizontalHeaderItem(column).text())
            self._add_actions(menu, column)
        self._popup(menu, pos)

    def _popup(self, menu: QtWidgets.QMenu, pos: QtCore.QPoint) -> None:
        menu.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        menu.addSeparator()
        menu.addAction("Reset columns", self._reset)
        menu.popup(self.header.viewport().mapToGlobal(pos))

    def _move(self, column: int, step: int) -> None:
        visual = self.header.visualIndex(column)
        target = visual + step
        if int(self.fixed_first is not None) <= target < self.header.count():
            self.header.moveSection(visual, target)

    def _add_actions(self, menu: QtWidgets.QMenu, column: int) -> None:
        header = self.header
        visual = header.visualIndex(column)
        step = 3 * self.table.fontMetrics().averageCharWidth()
        minimum = header.minimumSectionSize()
        menu.addAction(
            "Widen",
            lambda: header.resizeSection(column, header.sectionSize(column) + step),
        )
        menu.addAction(
            "Narrow",
            lambda: header.resizeSection(
                column, max(minimum, header.sectionSize(column) - step)
            ),
        ).setEnabled(header.sectionSize(column) > minimum)
        menu.addAction(
            "Automatic width", lambda: self._automatic_width(column)
        ).setEnabled(column in self.widths)
        menu.addAction("Move left", lambda: self._move(column, -1)).setEnabled(
            visual > int(self.fixed_first is not None)
        )
        menu.addAction("Move right", lambda: self._move(column, 1)).setEnabled(
            visual + 1 < header.count()
        )
