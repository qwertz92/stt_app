"""Every data column can be arranged, without losing the underlying row."""

import pytest
import shiboken6
from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from test_benchmark_results_ux import _dialog, _dispose, _stored_entry
from test_benchmark_transcript_ui import _entry, _run
from test_history_dialog import _entry as history_entry

from stt_app.benchmark_history import BenchmarkHistoryStore
from stt_app.benchmark_ui_state import BenchmarkUIStateStore
from stt_app.history_dialog import HistoryDialog
from stt_app.settings_dialog_benchmark import (
    BenchmarkResultsPanel,
    _BenchmarkDetailsView,
)
from stt_app.settings_store import SettingsStore
from stt_app.transcript_history import TranscriptHistoryStore
from stt_app.ui_feedback import transcript_preview


def _assert_interactive(table, *, first_data=0):
    header = table.horizontalHeader()
    assert header.sectionsMovable()
    for pos in range(first_data, header.count()):
        column = header.logicalIndex(pos)
        assert header.sectionResizeMode(column) == QtWidgets.QHeaderView.Interactive


def test_invalid_table_preferences_do_not_discard_other_layouts(tmp_path):
    path = tmp_path / "layout.json"
    path.write_text('{"bad_columns": {"identities": 99}}', encoding="utf-8")
    results = BenchmarkUIStateStore(path)
    results.save_columns(("Model",), {0: 335}, [])
    other = BenchmarkUIStateStore(path, column_key="bad_columns")
    assert other.columns(("Preview",)) == ({}, [])
    assert results.columns(("Model",)) == ({0: 335}, [])


@pytest.mark.pixel_exact
def test_history_text_grows_with_window_and_timestamp_has_room(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = TranscriptHistoryStore(tmp_path / "history.json")
    store.save([history_entry("long dictation " * 85)])
    history = HistoryDialog(
        history_store=store, settings_store=SettingsStore(tmp_path / "prefs.json")
    )
    history.show()
    history.resize(820, 650)
    app.processEvents()
    table = history._table
    header = table.horizontalHeader()
    initial = header.sectionSize(3)
    previous = table.viewport().width()
    history.resize(history.width() + 330, history.height())
    app.processEvents()
    assert header.sectionSize(3) - initial == table.viewport().width() - previous > 0
    for column in range(3):
        need = table.fontMetrics().horizontalAdvance(table.item(0, column).text())
        assert header.sectionSize(column) >= need + 2 * 9 + 1
    header.resizeSection(3, 243)
    header.customContextMenuRequested.emit(
        QtCore.QPoint(header.sectionViewportPosition(3) + 1, 2)
    )
    menu = app.activePopupWidget()
    # A live update can resize the column while the menu stays open.
    table.setColumnWidth(3, 400)
    next(a for a in menu.actions() if a.text() == "Widen").trigger()
    assert table.columnWidth(3) > 400
    action = next(a for a in menu.actions() if a.text() == "Automatic width")
    action.trigger()
    menu.close()
    assert header.length() == table.viewport().width()
    _dispose(history)


@pytest.mark.pixel_exact
def test_benchmark_history_drag_rebuild_reopen_and_reset(tmp_path):
    dialog, app = _dialog()
    dialog._benchmark_history_store = BenchmarkHistoryStore(tmp_path / "bench.json")
    entry = _stored_entry("sample")
    dialog._benchmark_history_store.add_entry(entry)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    dialog._refresh_benchmark_history_list()
    QtTest.QTest.qWait(50)
    table = dialog.benchmark_history_list
    header = table.horizontalHeader()
    _assert_interactive(table)
    initial = header.sectionSize(0)
    assert initial >= table.sizeHintForColumn(0)
    edge = QtCore.QPoint(initial - 1, header.height() // 2)
    end = edge + QtCore.QPoint(54, 0)
    QtTest.QTest.mousePress(header.viewport(), QtCore.Qt.LeftButton, pos=edge)
    QtTest.QTest.mouseMove(header.viewport(), end)
    QtTest.QTest.mouseRelease(header.viewport(), QtCore.Qt.LeftButton, pos=end)
    width = header.sectionSize(0)
    assert width >= initial + 50
    header.moveSection(0, 1)
    dialog._pin_benchmark_history_columns()
    dialog._refresh_benchmark_history_list()
    table.setCurrentRow(0)
    assert (
        dialog._selected_benchmark_history_entry().identity_key()
        == entry.identity_key()
    )
    assert header.sectionSize(0) == width
    assert header.visualIndex(0) == 1
    assert not dialog.has_unsaved_changes()
    _dispose(dialog)
    again, _ = _dialog()
    again.tabs.setCurrentIndex(again._benchmark_tab_index)
    again.show()
    app.processEvents()
    table = again.benchmark_history_list
    header = table.horizontalHeader()
    assert header.sectionSize(0) == width
    assert header.visualIndex(0) == 1
    header.customContextMenuRequested.emit(QtCore.QPoint(4, 4))
    menu = app.activePopupWidget()
    reset = next(a for a in menu.actions() if a.text() == "Reset columns")
    reset.trigger()
    menu.close()
    assert header.visualIndex(0) == 0
    assert header.sectionSize(0) == initial
    _dispose(again)


def test_table_shortcuts_leave_row_menus_available(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history = HistoryDialog(
        history_store=TranscriptHistoryStore(tmp_path / "history.json"),
        settings_store=SettingsStore(tmp_path / "settings.json"),
    )
    details = _BenchmarkDetailsView()
    for table in (history._table, details.overview_table):
        keys = set()
        for shortcut in table.findChildren(QtGui.QShortcut):
            keys.update(map(QtGui.QKeySequence.toString, shortcut.keys()))
        assert "Shift+F10" not in keys
        assert "Ctrl+Shift+F10" in keys
    _dispose(details, history)
    _ = app


def test_column_popups_release_submenus_and_move_the_requested_column():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    details = _BenchmarkDetailsView()
    table = details.overview_table
    header = table.horizontalHeader()
    details.show()
    app.processEvents()
    for _ in range(3):
        details._overview_columns._keyboard_menu()
        menu = app.activePopupWidget()
        menu.close()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
    assert len(header.findChildren(QtWidgets.QMenu)) <= 1
    header.customContextMenuRequested.emit(QtCore.QPoint(3, 3))
    menu = app.activePopupWidget()
    move = next(a for a in menu.actions() if a.text() == "Move right")
    header.moveSection(0, 1)
    move.trigger()
    assert header.visualIndex(0) == 1
    menu.close()
    _dispose(details)


def test_layouts_are_disposed_with_their_ui_owner():
    dialog, app = _dialog()
    shared = dialog._benchmark_results_column_layout
    standalone = BenchmarkResultsPanel()
    own = standalone._column_layout
    layouts = [
        shared,
        shared.overview,
        shared.transcripts,
        own,
        own.overview,
        own.transcripts,
        dialog._history_columns.layout,
        dialog._plan_columns.layout,
    ]
    for window in (standalone, dialog):
        window.deleteLater()
        app.sendPostedEvents(window, QtCore.QEvent.DeferredDelete)
    assert not any(shiboken6.isValid(layout) for layout in layouts)


def test_detail_plan_and_transcript_columns_survive_refresh():
    dialog, app = _dialog()
    panel = dialog.benchmark_results_panel
    text = "read the complete sentence " * 10
    entry = _entry([_run(1, text)])
    panel.show_entry(entry)
    details = panel.details_view
    transcripts = details.transcripts_table
    for table in (details.overview_table, dialog.benchmark_plan_table, transcripts):
        _assert_interactive(table, first_data=int(table is transcripts))
        header = table.horizontalHeader()
        header.resizeSection(0, 217)
        header.moveSection(header.visualIndex(0), header.count() - 1)
    panel.show_entry(entry)
    dialog._refresh_benchmark_plan_from_widgets()
    app.processEvents()
    for table in (details.overview_table, dialog.benchmark_plan_table, transcripts):
        header = table.horizontalHeader()
        assert header.sectionSize(0) == 217
        assert header.visualIndex(0) == header.count() - 1
    assert transcripts.item(0, 5).text() == text.strip()
    header = transcripts.horizontalHeader()
    header.moveSection(2, 0)
    assert header.logicalIndex(0) == 6
    transcripts.header_check.click()
    assert transcripts.check_item(0).checkState() == QtCore.Qt.Checked
    _dispose(dialog)


@pytest.mark.pixel_exact
def test_moved_model_does_not_scroll_away_the_transcript_checkboxes():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    view.set_entry(_entry([_run(1, "first"), _run(2, "second")]))
    view.setCurrentIndex(1)
    view.resize(600, 500)
    view.show()
    table = view.transcripts_table
    header = table.horizontalHeader()
    header.resizeSection(5, 800)
    header.moveSection(header.visualIndex(0), header.count() - 1)
    QtTest.QTest.qWait(40)
    table.horizontalScrollBar().setValue(0)
    for row in (1, 0):
        point = table.visualItemRect(table.check_item(row)).center()
        QtTest.QTest.mouseClick(table.viewport(), QtCore.Qt.LeftButton, pos=point)
        app.processEvents()
        assert table.check_item(row).checkState() == QtCore.Qt.Checked
        assert table.horizontalScrollBar().value() == 0
    _dispose(view)


def test_both_history_surfaces_elide_only_at_the_available_width(tmp_path):
    dialog, app = _dialog()
    text = "Ein längerer Satz mit Umlauten. " * 9 + "Ende"
    store = TranscriptHistoryStore(tmp_path / "history.json")
    store.save([history_entry(text)])
    dialog._history_store = store
    dialog._refresh_history_list(force=True)
    assert dialog.history_list.item(0).text().endswith(text)
    assert (
        dialog.history_list.horizontalScrollBarPolicy() == QtCore.Qt.ScrollBarAlwaysOff
    )
    history = HistoryDialog(
        history_store=store, settings_store=SettingsStore(tmp_path / "settings.json")
    )
    table = history._table
    _assert_interactive(table)
    assert not table.wordWrap()
    assert table.item(0, 3).text() == text
    assert table.textElideMode() == QtCore.Qt.ElideRight
    table.horizontalHeader().moveSection(3, 0)
    table.selectRow(0)
    app.processEvents()
    assert history._detail.toPlainText() == text
    _dispose(history, dialog)


def test_new_benchmark_views_inherit_the_latest_details_before_the_save_timer():
    dialog, _app = _dialog()
    template = dialog._benchmark_results_column_layout
    original = dialog.benchmark_results_panel.details_view
    earlier = BenchmarkResultsPanel(column_layout=template)
    original.overview_table.setColumnWidth(0, 237)
    original.transcripts_table.setColumnWidth(1, 268)
    later = BenchmarkResultsPanel(column_layout=template)
    assert later.details_view.overview_table.columnWidth(0) == 237
    assert later.details_view.transcripts_table.columnWidth(1) == 268
    assert earlier.details_view.overview_table.columnWidth(0) != 237
    assert earlier.details_view.transcripts_table.columnWidth(1) != 268
    _dispose(earlier, later, dialog)


def test_leading_whitespace_does_not_consume_the_preview_budget():
    assert transcript_preview(" " * 4096 + "Hallo") == "Hallo"
