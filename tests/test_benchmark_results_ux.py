"""Benchmark results: run-order column, three-state sorting, no layout jump."""

from __future__ import annotations

import json
import math
import os
import threading

import pytest
from PySide6 import QtCore, QtTest, QtWidgets
from test_benchmark_transcript_ui import _entry, _run
from test_settings_dialog_connection import (
    _FakeLogger,
    _FakeSecretStore,
    _FakeSettingsStore,
)

from stt_app.benchmark_history import BenchmarkHistoryEntry, BenchmarkHistoryStore
from stt_app.local_benchmark import BenchmarkCase, BenchmarkRun
from stt_app.persistence import backup_path
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_dialog_benchmark import (
    _BENCHMARK_RESULT_STATUS_COLUMN,
    BenchmarkResultsPanel,
    BenchmarkResultsWindow,
    _benchmark_created_label,
)
from stt_app.settings_store import AppSettings

_RESULT_HEADERS = [
    "#",
    "Model",
    "Device",
    "Compute",
    "Load",
    "Avg",
    "RTF",
    "Status",
]


def _measured_case(model: str, rtf: float, *, device: str = "cpu") -> BenchmarkCase:
    return BenchmarkCase(
        model=model,
        device=device,
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=rtf * 10,
        runs=[
            BenchmarkRun(
                run_index=1,
                seconds=rtf * 2,
                audio_duration_seconds=2.0,
                real_time_factor=rtf,
                transcript_chars=5,
                transcript_words=1,
                detected_language="en",
                language_probability=0.9,
                transcript="hello",
            )
        ],
    )


def _failed_case(model: str, *, device: str = "cpu") -> BenchmarkCase:
    return BenchmarkCase(
        model=model,
        device=device,
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=math.nan,
        runs=[],
        error="the runtime refused this model",
    )


def _dialog() -> tuple[SettingsDialog, QtWidgets.QApplication]:
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    return dialog, app


def _mixed_cases() -> list[BenchmarkCase]:
    """Four cases in run order, one of them an error row with no numbers."""
    return [
        _measured_case("beta", 0.5),
        _measured_case("Alpha", 0.1),
        _failed_case("gamma"),
        _measured_case("Delta", 0.3),
    ]


def _column(table: QtWidgets.QTableWidget, column: int) -> list[str]:
    return [
        table.item(row, column).text() if table.item(row, column) else ""
        for row in range(table.rowCount())
    ]


def test_the_results_table_leads_with_the_run_order_of_every_case():
    dialog, app = _dialog()
    table = dialog.benchmark_results_table

    dialog.benchmark_results_panel.show_cases(_mixed_cases())

    assert table.columnCount() == len(_RESULT_HEADERS)
    assert [
        table.horizontalHeaderItem(column).text()
        for column in range(table.columnCount())
    ] == _RESULT_HEADERS
    assert _column(table, 0) == ["1", "2", "3", "4"]
    assert _column(table, 1) == ["beta", "Alpha", "gamma", "Delta"]
    header = table.horizontalHeader()
    # The user sizes and moves the columns; nothing stretches.
    for column in range(table.columnCount()):
        assert header.sectionResizeMode(column) == QtWidgets.QHeaderView.Interactive
    assert header.sectionsMovable() is True
    assert header.stretchLastSection() is False
    _ = app


def _dispose(*windows: QtWidgets.QWidget) -> None:
    """Close parentless results windows and delete them as the app deletes its own.

    A test builds the window without a parent, so Python owns it. Left to the
    garbage collector after `close()`, a window that had been shown or whose
    buttons had been clicked made the test process end with 0xC0000409 (or
    0xC0000005) after pytest had printed "N passed": measured 2026-12-08 for
    this file and for each such test run alone. The app parents its results
    windows to the Settings dialog and deletes them with `deleteLater`
    (`_forget_benchmark_results_window`); this does the same.
    """
    for window in windows:
        window.close()
        window.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def _wide_results_window(entry, layout=None):
    window = BenchmarkResultsWindow(
        entry,
        export_entry=lambda _entry: None,
        run_again=lambda _entry: None,
        column_layout=layout,
    )
    window.resize(1500, 600)
    window.show()
    app = QtWidgets.QApplication.instance()
    _settle_table(app, window.panel.results_table)
    return window


def test_a_wide_results_table_keeps_the_figures_beside_the_model_name():
    """With Model stretching, a maximised window put the model names at the
    far left and Status, RTF and Avg at the far right: a gap inside every
    row. The spare width now lies after the last column."""
    entry = _entry([_run(1, "hello")])
    window = _wide_results_window(entry)
    table = window.panel.results_table
    header = table.horizontalHeader()
    model = _RESULT_HEADERS.index("Model")

    assert header.length() < table.viewport().width() - 300
    assert header.sectionSize(model) == max(
        header.sectionSizeFromContents(model).width(), table.sizeHintForColumn(model)
    )
    for column in range(table.columnCount()):
        assert header.sectionSize(column) >= table.sizeHintForColumn(column), column
    _dispose(window)


def test_a_column_the_user_arranged_stays_so_in_the_next_window():
    """Widths and order are kept for the session: the app stores no window or
    header state anywhere, and the settings dialog lives as long as the app."""
    dialog, app = _dialog()
    layout = dialog._benchmark_results_column_layout
    entry = _entry([_run(1, "hello")])
    first = _wide_results_window(entry, layout)
    header = first.panel.results_table.horizontalHeader()
    model = _RESULT_HEADERS.index("Model")
    status = _RESULT_HEADERS.index("Status")

    header.resizeSection(model, 333)
    header.moveSection(header.visualIndex(status), 0)
    # A new run shown in the same window keeps what the user set.
    first.panel.show_entry(entry)
    assert header.sectionSize(model) == 333
    assert header.visualIndex(status) == 0
    _dispose(first)

    second = _wide_results_window(entry, layout)
    other = second.panel.results_table.horizontalHeader()

    assert other.sectionSize(model) == 333
    assert other.visualIndex(status) == 0
    # Columns the user left alone still follow their content.
    device = _RESULT_HEADERS.index("Device")
    assert device not in layout.widths
    _dispose(second)
    _ = app


def test_a_column_arranged_in_one_view_moves_none_that_is_already_open():
    """A width dragged in window A reached window B and the tab at their next
    redraw (a sort click, every live case), so a live update could move a
    column. The arrangement is a template a view reads once, when built."""
    dialog, app = _dialog()
    layout = dialog._benchmark_results_column_layout
    entry = _entry([_run(1, "hello")])
    first = _wide_results_window(entry, layout)
    second = _wide_results_window(entry, layout)
    tab_header = dialog.benchmark_results_table.horizontalHeader()
    dialog.benchmark_results_panel.begin_run("Running", ["large-v3-turbo"])
    _settle_table(app, dialog.benchmark_results_table)
    model = _RESULT_HEADERS.index("Model")
    status = _RESULT_HEADERS.index("Status")
    other = second.panel.results_table.horizontalHeader()
    before = [other.sectionSize(c) for c in range(other.count())]
    tab_before = [tab_header.sectionSize(c) for c in range(tab_header.count())]

    header = first.panel.results_table.horizontalHeader()
    header.resizeSection(model, 60)
    header.moveSection(header.visualIndex(status), 0)
    other.sectionClicked.emit(_RESULT_HEADERS.index("RTF"))
    dialog.benchmark_results_panel.show_live(
        "Running", [_measured_case("large-v3-turbo", 0.1)]
    )
    _settle_table(app, second.panel.results_table)

    assert [other.sectionSize(c) for c in range(other.count())] == before
    assert other.visualIndex(status) == status
    assert [tab_header.sectionSize(c) for c in range(tab_header.count())] == tab_before
    # A view opened afterwards starts as the one arranged last.
    third = _wide_results_window(entry, layout)
    newest = third.panel.results_table.horizontalHeader()
    assert newest.sectionSize(model) == 60
    assert newest.visualIndex(status) == 0
    _dispose(first, second, third)
    _ = app


def test_three_clicks_on_rtf_sort_up_then_down_then_back_to_the_run_order():
    """NaN rows carry no measurement, so they belong last in both directions."""
    dialog, app = _dialog()
    table = dialog.benchmark_results_table
    header = table.horizontalHeader()
    dialog.benchmark_results_panel.show_cases(_mixed_cases())
    rtf_column = _RESULT_HEADERS.index("RTF")

    header.sectionClicked.emit(rtf_column)

    assert _column(table, rtf_column) == ["0.100", "0.300", "0.500", "-"]
    assert _column(table, 0) == ["2", "4", "1", "3"]
    assert header.isSortIndicatorShown() is True
    assert header.sortIndicatorSection() == rtf_column
    assert header.sortIndicatorOrder() == QtCore.Qt.AscendingOrder

    header.sectionClicked.emit(rtf_column)

    assert _column(table, rtf_column) == ["0.500", "0.300", "0.100", "-"]
    assert _column(table, 0) == ["1", "4", "2", "3"]
    assert header.sortIndicatorSection() == rtf_column
    assert header.sortIndicatorOrder() == QtCore.Qt.DescendingOrder

    header.sectionClicked.emit(rtf_column)

    assert _column(table, 0) == ["1", "2", "3", "4"]
    assert _column(table, 1) == ["beta", "Alpha", "gamma", "Delta"]
    # -1 is Qt's "no section carries the indicator"; the flag itself stays on
    # because turning it off changes every ResizeToContents column's width.
    assert header.sortIndicatorSection() == -1
    assert header.isSortIndicatorShown() is True
    _ = app


def test_sorting_by_model_ignores_case():
    dialog, app = _dialog()
    table = dialog.benchmark_results_table
    header = table.horizontalHeader()
    dialog.benchmark_results_panel.show_cases(_mixed_cases())
    model_column = _RESULT_HEADERS.index("Model")

    header.sectionClicked.emit(model_column)

    assert _column(table, model_column) == ["Alpha", "beta", "Delta", "gamma"]

    header.sectionClicked.emit(model_column)

    assert _column(table, model_column) == ["gamma", "Delta", "beta", "Alpha"]
    _ = app


def test_ties_keep_the_order_the_cases_were_measured_in():
    dialog, app = _dialog()
    table = dialog.benchmark_results_table
    header = table.horizontalHeader()
    dialog.benchmark_results_panel.show_cases(
        [
            _measured_case("first", 0.2),
            _measured_case("second", 0.2),
            _measured_case("third", 0.1),
            _measured_case("fourth", 0.2),
        ]
    )
    rtf_column = _RESULT_HEADERS.index("RTF")

    header.sectionClicked.emit(rtf_column)

    assert _column(table, 1) == ["third", "first", "second", "fourth"]

    header.sectionClicked.emit(rtf_column)

    assert _column(table, 1) == ["first", "second", "fourth", "third"]
    _ = app


def test_a_case_finishing_mid_run_keeps_the_order_the_user_chose():
    """A finished case re-renders the table through `show_cases`."""
    dialog, app = _dialog()
    table = dialog.benchmark_results_table
    header = table.horizontalHeader()
    live: list[BenchmarkCase] = [_measured_case("beta", 0.5)]
    dialog.benchmark_results_panel.show_cases(list(live))
    rtf_column = _RESULT_HEADERS.index("RTF")
    header.sectionClicked.emit(rtf_column)
    header.sectionClicked.emit(rtf_column)

    live.append(_measured_case("Alpha", 0.1))
    dialog.benchmark_results_panel.show_cases(list(live))

    assert _column(table, rtf_column) == ["0.500", "0.100"]

    live.append(_measured_case("Delta", 0.9))
    dialog.benchmark_results_panel.show_cases(list(live))

    assert _column(table, rtf_column) == ["0.900", "0.500", "0.100"]
    assert _column(table, 0) == ["3", "1", "2"]
    _ = app


def _settle_table(app: QtWidgets.QApplication, table: QtWidgets.QTableWidget) -> None:
    """Pump until the table's scrollbars and section widths stop changing.

    When the rows do not fit, Qt shows the vertical scrollbar on a later
    event-loop pass than the one that added the rows, and the stretch column
    gives up the scrollbar's width at that moment. A geometry snapshot taken
    before it blames whatever happens next.
    """
    header = table.horizontalHeader()
    QtTest.QTest.qWait(100)
    previous: tuple[object, ...] | None = None
    for _ in range(50):
        app.processEvents()
        state = (
            table.verticalScrollBar().isVisible(),
            table.horizontalScrollBar().isVisible(),
            tuple(header.sectionSize(column) for column in range(table.columnCount())),
        )
        if state == previous:
            return
        previous = state


@pytest.mark.pixel_exact
def test_clicking_the_results_header_moves_nothing():
    dialog, app = _dialog()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    app.processEvents()
    # A dialog the 1024x768 CI runner can grant, and one that leaves the
    # results table 110 px: four 20 px rows under a 33 px header do not fit,
    # so the vertical scrollbar is part of the geometry under test. Measured
    # at this size: with one event-loop pass before the snapshot the first
    # click read as the stretch column losing 12 px (132 -> 120); settled
    # first, every click leaves all of it unchanged.
    dialog.resize(860, 700)
    app.processEvents()
    table = dialog.benchmark_results_table
    header = table.horizontalHeader()
    dialog.benchmark_results_panel.show_cases(_mixed_cases())
    _settle_table(app, table)
    assert table.verticalScrollBar().isVisible(), (
        "the rows fit, so the scrollbar case this test exists for is not measured"
    )

    def _geometry() -> dict[str, object]:
        return {
            "header_height": header.height(),
            "header_hint": header.sizeHint(),
            "sections": [
                header.sectionSize(column) for column in range(table.columnCount())
            ],
            "rows": [table.rowHeight(row) for row in range(table.rowCount())],
            "table": table.geometry(),
            "splitter": dialog.benchmark_results_splitter.sizes(),
        }

    before = _geometry()
    for column in range(table.columnCount()):
        for _click in range(3):
            header.sectionClicked.emit(column)
            app.processEvents()
            assert _geometry() == before, f"column {column} moved the layout"
    _ = app


def test_benchmark_explains_time_and_rtf_without_counting_initial_load_twice():
    dialog, app = _dialog()
    table = dialog.benchmark_results_table
    tips = {
        label: table.horizontalHeaderItem(i).toolTip()
        for i, label in enumerate(_RESULT_HEADERS)
    }
    history = dialog.benchmark_history_list
    best = next(
        history.horizontalHeaderItem(i).toolTip()
        for i in range(history.columnCount())
        if history.horizontalHeaderItem(i).text() == "Best RTF"
    )
    assert "Lowest average RTF" in best
    for tip in (best, tips["RTF"]):
        assert "Lower is faster" in tip
        assert "0.05" in tip and "3 seconds" in tip and "60 seconds" in tip
        assert "load time" in tip
        assert "retry" in tip
    assert "model" in tips["Load"] and "excluded" in tips["Load"]
    assert "transcription time" in tips["Avg"]
    _ = app


def test_every_results_column_says_how_sorting_works():
    dialog, app = _dialog()
    table = dialog.benchmark_results_table

    for column in range(table.columnCount()):
        tooltip = table.horizontalHeaderItem(column).toolTip()
        assert "a third click restores the run order" in tooltip, column
    # The device column's explanation is kept, not replaced.
    assert "runtime" in table.horizontalHeaderItem(2).toolTip()
    _ = app


def test_the_results_panel_shows_a_stored_run_on_its_own():
    """The panel is the whole Results view, usable outside the settings tab."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    panel = BenchmarkResultsPanel()
    entry = _entry([_run(1, "hello world"), _run(2, "hello world")])

    panel.show_entry(entry)

    assert panel.results_table.rowCount() == 1
    assert panel.results_table.item(0, 0).text() == "1"
    assert panel.results_table.item(0, 1).text() == "small"
    assert panel.details_view.toPlainText() == entry.summary
    assert panel.details_view.transcripts_table.rowCount() == 2
    assert panel.splitter.widget(0) is panel.results_table
    assert panel.splitter.widget(1) is panel.details_view

    panel.set_status_text("Running benchmark...")

    assert panel.details_view.toPlainText() == "Running benchmark..."
    assert panel.details_view.transcripts_table.rowCount() == 0

    panel.show_live("live summary", list(entry.cases))

    assert panel.results_table.rowCount() == 1
    assert panel.details_view.toPlainText() == "live summary"

    panel.clear()

    assert panel.results_table.rowCount() == 0
    assert panel.details_view.toPlainText() == ""
    _ = app


def test_a_cleared_panel_does_not_bring_the_result_back_on_the_next_sort():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    panel = BenchmarkResultsPanel()
    panel.show_cases(_mixed_cases())

    panel.clear()
    panel.results_table.horizontalHeader().sectionClicked.emit(1)

    assert panel.results_table.rowCount() == 0
    _ = app


def test_the_benchmark_tab_addresses_the_panels_own_widgets():
    dialog, app = _dialog()

    panel = dialog.benchmark_results_panel
    assert isinstance(panel, BenchmarkResultsPanel)
    assert dialog.benchmark_results_table is panel.results_table
    assert dialog.benchmark_summary_text is panel.details_view
    assert dialog.benchmark_results_splitter is panel.splitter
    assert dialog.benchmark_transcripts_table is panel.details_view.transcripts_table
    assert dialog.benchmark_transcript_text is panel.details_view.transcript_text
    _ = app


def _history_dialog(tmp_path, entries: list[BenchmarkHistoryEntry]):
    dialog, app = _dialog()
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    for entry in entries:
        dialog._benchmark_history_store.add_entry(entry)
    dialog._refresh_benchmark_history_list()
    return dialog, app


def _stored_entry(transcript: str) -> BenchmarkHistoryEntry:
    return _entry([_run(1, transcript)])


def test_two_stored_runs_get_two_windows_and_one_run_gets_one(tmp_path):
    first = _stored_entry("first run")
    second = _stored_entry("second run")
    # `identity_key` is (created_at, status, summary); both differ here.
    second.summary = "Benchmark summary:\nthe other run"
    dialog, app = _history_dialog(tmp_path, [first, second])

    dialog._open_benchmark_results_window(first)
    dialog._open_benchmark_results_window(second)
    app.processEvents()

    assert len(dialog._benchmark_result_windows) == 2
    first_window = dialog._benchmark_result_windows[first.identity_key()]
    second_window = dialog._benchmark_result_windows[second.identity_key()]
    assert first_window is not second_window
    assert first_window.isVisible() is True
    assert second_window.isVisible() is True

    dialog._open_benchmark_results_window(first)
    app.processEvents()

    assert len(dialog._benchmark_result_windows) == 2
    assert dialog._benchmark_result_windows[first.identity_key()] is first_window
    first_window.close()
    second_window.close()
    app.processEvents()
    _ = app


def test_a_results_window_shows_the_entry_and_exports_exactly_it():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    entry = _stored_entry("exported run")
    exported: list[BenchmarkHistoryEntry] = []
    again: list[BenchmarkHistoryEntry] = []
    window = BenchmarkResultsWindow(
        entry, export_entry=exported.append, run_again=again.append
    )

    assert window.isModal() is False
    assert window.windowFlags() & QtCore.Qt.Window
    assert window.minimumSize() == QtCore.QSize(560, 400)
    assert "sample.wav" in window.windowTitle()
    assert window.windowTitle().startswith("Benchmark ")
    assert window.panel.results_table.rowCount() == 1
    assert window.panel.results_table.item(0, 1).text() == "small"
    assert window.panel.details_view.toPlainText() == entry.summary

    window.export_button.click()

    assert exported == [entry]
    window.run_again_button.click()
    assert again == [entry]
    _dispose(window)
    _ = app


def test_a_results_window_sorts_on_its_own():
    """Two windows are opened to compare runs; one sort must not move another."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = BenchmarkResultsWindow(
        _stored_entry("one"),
        export_entry=lambda _e: None,
        run_again=lambda _e: None,
    )
    window.panel.show_cases(_mixed_cases())
    other = BenchmarkResultsPanel()
    other.show_cases(_mixed_cases())

    window.panel.results_table.horizontalHeader().sectionClicked.emit(
        _RESULT_HEADERS.index("RTF")
    )

    assert _column(window.panel.results_table, 0) == ["2", "4", "1", "3"]
    assert _column(other.results_table, 0) == ["1", "2", "3", "4"]
    _dispose(window)
    _ = app


def test_deleting_a_history_entry_closes_its_window(monkeypatch, tmp_path):
    entry = _stored_entry("doomed run")
    dialog, app = _history_dialog(tmp_path, [entry])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QtWidgets.QMessageBox.Yes),
    )
    dialog.benchmark_history_list.setCurrentRow(0)
    dialog._open_benchmark_results_window(entry)
    app.processEvents()
    assert dialog._benchmark_result_windows

    dialog._delete_selected_benchmark_history()
    app.processEvents()

    assert dialog._benchmark_result_windows == {}
    _ = app


def test_clearing_the_history_closes_every_results_window(monkeypatch, tmp_path):
    first = _stored_entry("first run")
    second = _stored_entry("second run")
    second.summary = "Benchmark summary:\nthe other run"
    dialog, app = _history_dialog(tmp_path, [first, second])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QtWidgets.QMessageBox.Yes),
    )
    dialog._open_benchmark_results_window(first)
    dialog._open_benchmark_results_window(second)
    app.processEvents()
    assert len(dialog._benchmark_result_windows) == 2

    dialog._clear_benchmark_history()
    app.processEvents()

    assert dialog._benchmark_result_windows == {}
    _ = app


def test_a_stored_run_can_be_opened_in_a_window_while_a_benchmark_runs(tmp_path):
    """A pop-out only reads the entry, so it cannot disturb the running case list."""
    entry = _stored_entry("stored run")
    dialog, app = _history_dialog(tmp_path, [entry])
    dialog.benchmark_history_list.setCurrentRow(0)
    dialog._current_benchmark_entry = entry
    dialog._update_benchmark_actions()

    assert dialog.open_benchmark_results_window_button.isEnabled() is True
    assert dialog.export_benchmark_results_button.isEnabled() is True

    dialog._active_benchmark_thread = threading.Thread(target=lambda: None)
    dialog._update_benchmark_actions()

    assert dialog.export_benchmark_results_button.isEnabled() is False
    assert dialog.delete_benchmark_history_button.isEnabled() is False
    assert dialog.open_benchmark_results_window_button.isEnabled() is True

    dialog._active_benchmark_thread = None
    # `_selected_benchmark_history_entry` reads the selection; an invalid
    # current cell clears it along with the current row.
    dialog.benchmark_history_list.setCurrentCell(-1, -1)
    dialog._current_benchmark_entry = None
    dialog._update_benchmark_actions()

    assert dialog.open_benchmark_results_window_button.isEnabled() is False
    _ = app


def _button_row_of(button: QtWidgets.QPushButton) -> list[QtWidgets.QWidget]:
    """The widgets of the layout row that holds *button*, in visual order."""
    pending: list[QtWidgets.QLayout] = [button.parentWidget().layout()]
    while pending:
        layout = pending.pop()
        if layout is None:
            continue
        widgets: list[QtWidgets.QWidget] = []
        for index in range(layout.count()):
            item = layout.itemAt(index)
            nested = item.layout()
            if nested is not None:
                pending.append(nested)
            widget = item.widget()
            if widget is not None:
                widgets.append(widget)
        if button in widgets:
            return widgets
    return []


def test_history_and_results_share_one_action_row():
    """History had Export Selected, Open in Window, Delete Selected and Clear
    History; Results had Clear Loaded, Open in Window and Export Loaded. With
    one run selected and shown that was two Opens and two Exports for the same
    run, so the tab has one row: what acts on the shown run, then History's
    own two. Compare (N)... and its hint, which the shown run's details view
    owns, sit between them."""
    dialog, app = _dialog()
    details = dialog.benchmark_results_panel.details_view

    assert _button_row_of(dialog.open_benchmark_results_window_button) == [
        dialog.open_benchmark_results_window_button,
        dialog.export_benchmark_results_button,
        dialog.run_benchmark_again_button,
        dialog.clear_benchmark_results_button,
        details.compare_button,
        details.compare_hint,
        dialog.delete_benchmark_history_button,
        dialog.clear_benchmark_history_button,
    ]
    assert [
        widget.text()
        for widget in _button_row_of(dialog.open_benchmark_results_window_button)
        if isinstance(widget, QtWidgets.QPushButton)
    ] == [
        "Open in Window",
        "Export...",
        "Run Again...",
        "Clear Loaded",
        "Compare (0)...",
        "Delete Selected",
        "Clear History",
    ]
    assert not hasattr(dialog, "export_benchmark_history_button")
    assert not hasattr(dialog, "open_benchmark_history_window_button")
    _ = app


def test_open_and_export_act_on_the_shown_run_or_else_the_selected_row(tmp_path):
    """One Open and one Export now serve the two cases the old rows split.

    Idle, the selected row is the shown run. A run whose history write failed
    is shown and in no row (Export is then the only way to keep it), and a
    Ctrl+click deselect leaves the shown run on screen with no row selected:
    the shown run is the target in both. While a benchmark runs nothing stored
    is shown, so Open in Window takes the selected row and Export waits.
    """
    shown = _stored_entry("shown run")
    other = _stored_entry("other run")
    other.summary = "Benchmark summary:\nthe other run"
    dialog, app = _history_dialog(tmp_path, [shown, other])
    opened: list[str] = []
    dialog._open_benchmark_results_window = lambda entry: opened.append(entry.summary)
    exported: list[str] = []
    dialog._export_benchmark_entry = lambda entry: exported.append(entry.summary)

    dialog.benchmark_history_list.setCurrentRow(0)
    first = dialog._current_benchmark_entry
    dialog.open_benchmark_results_window_button.click()
    dialog.export_benchmark_results_button.click()
    assert opened == [first.summary] and exported == [first.summary]

    # Ctrl+click deselect: shown, nothing selected.
    dialog.benchmark_history_list.selectionModel().clearSelection()
    dialog._update_benchmark_action_row()
    assert dialog.open_benchmark_results_window_button.isEnabled() is True
    assert dialog.export_benchmark_results_button.isEnabled() is True
    assert dialog.delete_benchmark_history_button.isEnabled() is False
    dialog.export_benchmark_results_button.click()
    assert exported[-1] == first.summary

    # A run is active: nothing stored is shown, the selected row is opened.
    dialog._clear_benchmark_results()
    dialog._active_benchmark_thread = threading.Thread(target=lambda: None)
    dialog.benchmark_history_list.setCurrentRow(1)
    chosen = dialog._selected_benchmark_history_entry()
    assert dialog._current_benchmark_entry is None
    assert dialog.open_benchmark_results_window_button.isEnabled() is True
    assert dialog.export_benchmark_results_button.isEnabled() is False
    dialog.open_benchmark_results_window_button.click()
    assert opened[-1] == chosen.summary
    dialog._active_benchmark_thread = None
    _ = app


def test_minimising_the_settings_dialog_keeps_the_benchmark_windows(tmp_path):
    """Qt sends a hideEvent for a minimise too, and a minimise is no dismissal.

    The Run Benchmark window and every pop-out were hidden there exactly as
    on a Close, and nothing re-showed them on the restore: minimising
    Settings once took them off screen for the rest of the session.
    """
    entry = _stored_entry("minimised run")
    dialog, app = _history_dialog(tmp_path, [entry])
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    dialog._open_benchmark_window()
    dialog._open_benchmark_results_window(entry)
    app.processEvents()
    popout = dialog._benchmark_result_windows[entry.identity_key()]
    assert dialog.benchmark_window.isVisible() and popout.isVisible()

    dialog.showMinimized()
    for _ in range(10):
        app.processEvents()
    if not dialog.isMinimized():
        pytest.skip("the window manager did not minimise the dialog")

    assert dialog.benchmark_window.isVisible() is True
    assert popout.isVisible() is True

    dialog.showNormal()
    for _ in range(10):
        app.processEvents()

    assert dialog.benchmark_window.isVisible() is True
    assert popout.isVisible() is True

    # A dismissal still takes both with it.
    dialog.reject()
    app.processEvents()

    assert dialog.benchmark_window.isVisible() is False
    assert popout.isVisible() is False
    _ = app


def test_deleting_an_entry_whose_window_is_hidden_drops_it_from_the_registry(
    monkeypatch, tmp_path
):
    """`QDialog.close()` rejects -- and so emits `finished` -- only while visible.

    A pop-out hidden with the settings dialog closed silently, so the key
    and the window stayed in the registry for the life of the app.
    """
    entry = _stored_entry("hidden run")
    dialog, app = _history_dialog(tmp_path, [entry])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QtWidgets.QMessageBox.Yes),
    )
    dialog.benchmark_history_list.setCurrentRow(0)
    dialog._open_benchmark_results_window(entry)
    app.processEvents()
    dialog._hide_benchmark_window()
    window = dialog._benchmark_result_windows[entry.identity_key()]
    assert window.isVisible() is False

    dialog._delete_selected_benchmark_history()
    app.processEvents()

    assert dialog._benchmark_result_windows == {}
    _ = app


def test_clearing_the_history_drops_hidden_windows_too(monkeypatch, tmp_path):
    first = _stored_entry("first run")
    second = _stored_entry("second run")
    second.summary = "Benchmark summary:\nthe other run"
    dialog, app = _history_dialog(tmp_path, [first, second])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QtWidgets.QMessageBox.Yes),
    )
    dialog._open_benchmark_results_window(first)
    dialog._open_benchmark_results_window(second)
    app.processEvents()
    dialog._hide_benchmark_window()
    assert len(dialog._benchmark_result_windows) == 2

    dialog._clear_benchmark_history()
    app.processEvents()

    assert dialog._benchmark_result_windows == {}
    _ = app


def test_a_deselected_history_row_offers_no_actions(tmp_path):
    """A Ctrl+click on the selected row deselects it and leaves it current.

    The action row read `currentRow()`, so Open in Window and Delete
    Selected stayed enabled and acted on a row nothing showed as selected.
    """
    entry = _stored_entry("deselected run")
    dialog, app = _history_dialog(tmp_path, [entry])
    table = dialog.benchmark_history_list
    table.setCurrentRow(0)
    dialog._update_benchmark_action_row()
    assert dialog.delete_benchmark_history_button.isEnabled() is True

    table.selectionModel().clearSelection()
    dialog._update_benchmark_action_row()

    assert table.currentRow() == 0
    assert dialog._selected_benchmark_history_entry() is None
    assert dialog.delete_benchmark_history_button.isEnabled() is False
    _ = app


def test_a_created_stamp_the_local_clock_cannot_place_is_shown_as_is():
    """`astimezone` raises OSError at the ends of the datetime range, and a
    hand-edited stamp there kept the dialog from being built."""
    stamp = "0001-01-01T00:00:00+00:00"

    assert _benchmark_created_label(stamp) == stamp


@pytest.mark.pixel_exact
def test_the_dialog_cannot_be_dragged_narrower_than_its_widest_tab():
    """The explicit 520 px minimum predates the third History action button.

    Between 520 px and the 611 px the Benchmark tab needs, every caption in
    that row was clipped -- and `minimumSizeHint` reports that width only
    with the tab current and painted, so the pin follows the tab switch. The
    budget keeps a later widget from raising the minimum unnoticed: one
    label once took the layout's minimum to 1109 px.
    """
    dialog, app = _dialog()
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    # Let the pin the show schedules fire on the first tab, so the one the
    # tab switch schedules is what the assertions below depend on.
    QtTest.QTest.qWait(50)
    app.processEvents()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    QtTest.QTest.qWait(50)
    app.processEvents()
    # The page is a scroll area, whose own hint is a fixed 72 px: its need is
    # its content's width plus the vertical bar it may show.
    page = dialog.tabs.widget(dialog._benchmark_tab_index)
    needed = (
        page.widget().minimumSizeHint().width()
        + page.verticalScrollBar().sizeHint().width()
    )

    point_size = app.font().pointSizeF()
    if point_size != 9.0:
        # Windows' "Text size" raises the application font without the DPI:
        # measured 720 px at 11.25 pt, 813 at 13.5 and 1025 at 18. The
        # budget is a 9 pt number, so on such a machine the test says what
        # it saw instead of failing on a healthy dialog.
        dialog.hide()
        pytest.skip(
            f"the 740 px budget was measured at 9 pt; this session runs at "
            f"{point_size} pt and the dialog needs {needed} px"
        )
    # 611 px with four History buttons; 508 since selecting a row shows it
    # and Load Selected went (2026-10-03); 616 with Run Again... as the sixth
    # (2026-12-08); 729 with Compare (N)... as the seventh (2026-12-08). The
    # dialog's own minimum (842, Providers) is above all.
    assert needed <= 740, needed
    assert dialog.minimumWidth() >= needed

    dialog.tabs.setCurrentIndex(0)
    dialog.resize(520, dialog.height())
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    QtTest.QTest.qWait(50)
    app.processEvents()

    assert dialog.width() == dialog.minimumWidth()
    row = _button_row_of(dialog.open_benchmark_results_window_button)
    # Seven buttons and Compare's hint, which elides into the spare width.
    assert len(row) == 8
    for widget in row:
        if isinstance(widget, QtWidgets.QPushButton):
            assert widget.width() >= widget.sizeHint().width(), widget
    dialog.hide()
    _ = app


@pytest.mark.pixel_exact
def test_a_dialog_opened_on_the_benchmark_tab_is_pinned_by_the_show():
    """A tab made current while the dialog is hidden pins nothing usable:
    the page reports its full width only once painted. The show has to
    measure again, or the minimum stays what the hidden page reported until
    the next tab switch.

    The constructor pins as well now (so the window opens at its final
    width), and at 9 pt the tab bar's need is above the painted Benchmark
    page's; the test clears that first pin, so the minimum it then reads can
    only have come from the show."""
    dialog, app = _dialog()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    QtTest.QTest.qWait(50)
    app.processEvents()
    dialog.setMinimumWidth(0)

    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    QtTest.QTest.qWait(50)
    app.processEvents()
    needed = dialog.minimumSizeHint().width()

    assert needed > 0
    assert dialog.minimumWidth() >= needed
    dialog.hide()
    _ = app


def test_the_benchmark_header_row_widgets_share_the_buttons_rendered_height():
    """The row's label and bar were pinned to the button's unpolished height.

    Measured before the button was a child of the styled dialog it reported
    26 px; polished, its QSS box makes it 34, so the label and the bar sat
    8 px short beside it.
    """
    dialog, app = _dialog()
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    app.processEvents()
    rendered = dialog.open_benchmark_window_button.sizeHint().height()

    assert rendered > 0
    assert dialog.benchmark_status_label.minimumHeight() == rendered
    assert dialog.benchmark_status_label.maximumHeight() == rendered
    assert dialog.benchmark_progress_bar.minimumHeight() == rendered
    assert dialog.benchmark_progress_bar.maximumHeight() == rendered
    dialog.hide()
    _ = app


def _let_the_pin_fire(app: QtWidgets.QApplication) -> None:
    QtTest.QTest.qWait(50)
    app.processEvents()


def test_a_transient_bottom_status_does_not_pin_the_dialogs_width():
    """The pin read the dialog's own hint, and the dialog's root layout holds
    the bottom status line, whose text after a failed save is the whole
    exception message -- 172 to 468 characters. A tab switch or a reopen
    inside the three seconds it showed pinned that width for the life of
    the app: measured, 3077 px on a 2560 px screen, with the message long
    gone and no way to drag the dialog back. The pin measures the tab
    widget, and nothing outside it can raise the minimum -- the engine line
    is the other root-level label.
    """
    dialog, app = _dialog()
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    _let_the_pin_fire(app)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    _let_the_pin_fire(app)
    pinned = dialog.minimumWidth()
    assert pinned > 520

    dialog._set_bottom_status("Failed to save settings: " + "x" * 440, "#b71c1c")
    dialog.engine_indicator.setText("Engine: " + "y" * 400)
    dialog.tabs.setCurrentIndex(0)
    _let_the_pin_fire(app)
    dialog.hide()
    dialog.show()
    _let_the_pin_fire(app)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    _let_the_pin_fire(app)

    assert dialog.minimumWidth() == pinned
    dialog._set_bottom_status("")
    dialog._update_engine_indicator()
    dialog.hide()
    _ = app


def test_the_pin_stops_at_the_screen(monkeypatch):
    """A minimum the screen cannot host puts Save and Close past its edge
    with no way back short of restarting the app: `setMinimumWidth` holds
    whatever `_apply_initial_dialog_size` fitted to the screen before it."""
    dialog, app = _dialog()
    monkeypatch.setattr(
        dialog, "_available_dialog_size", lambda: QtCore.QSize(580, 700)
    )
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    _let_the_pin_fire(app)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    _let_the_pin_fire(app)

    # What the pin asks for (the tab bar's need), not the dialog's own hint.
    assert dialog._content_minimum_width() > 580
    assert dialog.minimumWidth() == 580
    dialog.hide()
    _ = app


def test_a_stored_case_whose_error_is_a_number_still_renders(tmp_path):
    """The results table hands a case's `error` to a tooltip, which takes a
    string only; a hand-edited number raised TypeError inside `show_entry`,
    which is Load Selected and Open in Window alike. The reader keeps such
    a value as its text."""
    dialog, app = _history_dialog(tmp_path, [_stored_entry("first run")])
    path = tmp_path / "benchmark_history.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload[0]["cases"][0]["error"] = 42
    path.write_text(json.dumps(payload), encoding="utf-8")
    entry = BenchmarkHistoryStore(path=path).recent_entries(1)[0]

    dialog.benchmark_results_panel.show_entry(entry)

    status = dialog.benchmark_results_table.item(0, _BENCHMARK_RESULT_STATUS_COLUMN)
    assert status.toolTip() == "42"
    _ = app


def test_the_history_list_rates_a_run_by_its_measured_cases(tmp_path):
    """`min` over a NaN depends on the order the cases come in: a stored run
    whose first case had no numbers read "-" in the Best RTF column while
    its second case had measured 0.500."""
    template = _stored_entry("template")
    entry = BenchmarkHistoryEntry.new(
        status="completed",
        summary="two cases",
        options=template.options,
        cases=[_measured_case("alpha", math.nan), _measured_case("beta", 0.5)],
    )
    dialog, app = _history_dialog(tmp_path, [entry])

    assert dialog.benchmark_history_list.item(0, 3).text() == "0.500"
    _ = app


@pytest.mark.parametrize(
    ("selected_name", "overwrite"),
    [
        ("report.txt", QtWidgets.QMessageBox.No),
        ("report.txt", QtWidgets.QMessageBox.Yes),
        ("report.csv", QtWidgets.QMessageBox.No),
        ("report.csv", QtWidgets.QMessageBox.Yes),
    ],
    ids=["decline-changed-name", "confirm-changed-name", "decline", "confirm"],
)
def test_export_requires_agreement_for_the_file_it_actually_replaces(
    selected_name, overwrite, monkeypatch, tmp_path
):
    dialog, app = _dialog()
    entry = _stored_entry("exported transcript")
    target = tmp_path / "report.csv"
    original = b"existing,unrelated,data\n"
    target.write_bytes(original)

    def _select(*_args, options=None):
        assert options == QtWidgets.QFileDialog.Option.DontConfirmOverwrite
        return str(tmp_path / selected_name), "CSV files (*.csv)"

    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getSaveFileName",
        staticmethod(_select),
    )
    prompts = []

    def _answer(_parent, _title, message, buttons, default_button):
        prompts.append(message)
        assert buttons == (QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
        assert default_button == QtWidgets.QMessageBox.No
        return overwrite

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", staticmethod(_answer))

    dialog._export_benchmark_entry(entry)

    if overwrite == QtWidgets.QMessageBox.No:
        assert target.read_bytes() == original
    else:
        assert b"exported transcript" in target.read_bytes()
    assert len(prompts) == 1
    assert str(target) in prompts[0]
    if selected_name != target.name:
        assert not (tmp_path / selected_name).exists()
    _ = app


@pytest.mark.parametrize("selected_name", ["report.csv", "report.txt"])
def test_export_preserves_a_file_created_just_before_publication(
    selected_name, monkeypatch, tmp_path
):
    dialog, app = _dialog()
    target = tmp_path / "exports" / "report.csv"
    target.parent.mkdir()
    original = b"created by another program"
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getSaveFileName",
        staticmethod(
            lambda *_a, **_k: (
                str(target.with_name(selected_name)),
                "CSV files (*.csv)",
            )
        ),
    )
    warnings = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, message: warnings.append(message)),
    )
    fsync = os.fsync

    def create_destination_after_staging(fd):
        fsync(fd)
        assert not target.exists()
        target.write_bytes(original)

    monkeypatch.setattr(os, "fsync", create_destination_after_staging)

    dialog._export_benchmark_entry(_stored_entry("exported transcript"))

    assert target.read_bytes() == original
    assert list(target.parent.iterdir()) == [target]
    assert len(warnings) == 1 and str(target) in warnings[0]
    assert dialog.benchmark_status_label.text().startswith("Export failed")
    _ = app


def test_export_does_not_replace_a_different_file_after_confirmation(
    monkeypatch, tmp_path
):
    dialog, app = _dialog()
    target = tmp_path / "exports" / "report.csv"
    target.parent.mkdir()
    target.write_bytes(b"the file in the overwrite prompt")
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getSaveFileName",
        staticmethod(
            lambda *_a, **_k: (str(target.with_suffix(".txt")), "CSV files (*.csv)")
        ),
    )
    newer = b"a different file created while the prompt was open"
    replacement = target.with_name("replacement.csv")
    replacement.write_bytes(newer)

    def confirm(*_args):
        replacement.replace(target)
        return QtWidgets.QMessageBox.Yes

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", staticmethod(confirm))
    warnings = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, message: warnings.append(message)),
    )

    dialog._export_benchmark_entry(_stored_entry("exported transcript"))

    assert target.read_bytes() == newer
    assert list(target.parent.iterdir()) == [target]
    assert len(warnings) == 1 and str(target) in warnings[0]
    _ = app


def test_a_failed_export_replaces_the_previous_exports_status(monkeypatch, tmp_path):
    """The `except` arm showed the warning box and returned, so after
    dismissing "Export failed" the tab still read "Benchmark exported to
    ..." naming the previous export's file."""
    dialog, app = _history_dialog(tmp_path, [_stored_entry("first run")])
    entry = dialog._benchmark_history_store.recent_entries(1)[0]
    target = tmp_path / "ok.csv"
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *_a, **_k: (str(target), "CSV files (*.csv)")),
    )
    warnings: list[str] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, text, *_a, **_k: warnings.append(text)),
    )

    dialog._export_benchmark_entry(entry)
    assert dialog.benchmark_status_label.text() == f"Benchmark exported to {target}."
    target.unlink()

    def _refuse(*_a, **_k):
        raise RuntimeError("int too large to convert to float")

    monkeypatch.setattr(
        "stt_app.settings_dialog_benchmark.export_benchmark_entry", _refuse
    )
    dialog._export_benchmark_entry(entry)

    assert warnings == [
        "Failed to export benchmark results: int too large to convert to float"
    ]
    assert dialog.benchmark_status_label.text().startswith("Export failed")
    _ = app


def test_tab_leaves_the_benchmark_tables():
    """`tabKeyNavigation` cycles a table's cells forever, so a keyboard user
    who had selected a History row with the arrows could not reach the five
    buttons that selection enables (measured: 26 Tab presses, all inside the
    table), and Tab off "Clear History" was trapped in the Results table."""
    dialog, app = _dialog()
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    app.processEvents()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    app.processEvents()
    tables = [
        dialog.benchmark_history_list,
        dialog.benchmark_results_table,
        dialog.benchmark_transcripts_table,
        dialog.benchmark_plan_table,
    ]
    assert [table.tabKeyNavigation() for table in tables] == [False] * 4

    table = dialog.benchmark_history_list
    table.setFocus()
    app.processEvents()
    assert dialog.focusWidget() is table

    QtTest.QTest.keyClick(table, QtCore.Qt.Key_Tab)
    app.processEvents()

    assert dialog.focusWidget() is not table
    dialog.hide()
    _ = app


def _damage_the_history_file(dialog) -> None:
    """A file another program damaged while Settings is open, its backup
    with it (a sync client mirrors both). The store quarantines the pair on
    its next read and then holds nothing."""
    path = dialog._benchmark_history_store._path
    for damaged in (path, backup_path(path)):
        damaged.write_text("{not json", encoding="utf-8")


def test_a_delete_that_finds_nothing_refreshes_the_list(monkeypatch, tmp_path):
    """The store re-reads the file for the delete, and a damaged file is
    quarantined on that read -- so the store was empty while the table kept
    its rows for the rest of the session, under a line saying only that the
    entry was not found."""
    dialog, app = _history_dialog(tmp_path, [_stored_entry("damaged run")])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QtWidgets.QMessageBox.Yes),
    )
    dialog.benchmark_history_list.setCurrentRow(0)
    assert dialog.benchmark_history_list.rowCount() == 1
    _damage_the_history_file(dialog)

    dialog._delete_selected_benchmark_history()
    app.processEvents()

    assert dialog.benchmark_history_list.rowCount() == 0
    assert (
        dialog.benchmark_status_label.text()
        == "Selected benchmark entry was not found."
    )
    _ = app


def test_a_clear_that_finds_nothing_refreshes_the_list(tmp_path):
    """Same road through Clear History: the store counted nothing and the
    action returned before the refresh."""
    dialog, app = _history_dialog(tmp_path, [_stored_entry("damaged run")])
    assert dialog.benchmark_history_list.rowCount() == 1
    _damage_the_history_file(dialog)

    dialog._clear_benchmark_history()
    app.processEvents()

    assert dialog.benchmark_history_list.rowCount() == 0
    _ = app


def test_a_delete_is_refused_while_the_history_cannot_be_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """A store that cannot read its file refuses to write it.

    The rows on screen came from an earlier load, so the action is reachable
    while another program holds the file. `delete_entry` raises
    `StoreUnavailableError` there rather than writing what it could not read;
    unguarded that escapes into the Qt slot, and the traceback goes to a
    stderr a windowed build does not have.
    """
    dialog, app = _history_dialog(tmp_path, [_stored_entry("a stored run")])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QtWidgets.QMessageBox.Yes),
    )
    dialog.benchmark_history_list.setCurrentRow(0)
    path = dialog._benchmark_history_store._path

    with files_no_read_gets_past(path, backup_path(path)):
        dialog._delete_selected_benchmark_history()
    app.processEvents()

    status = dialog.benchmark_status_label.text()
    assert "could not be read" in status
    assert "benchmark_history.json" in status
    assert dialog._benchmark_history_store.count() == 1
    _ = app


def test_a_clear_is_refused_while_only_the_primary_cannot_be_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """The count comes from the backup, so the flow reaches the write.

    `_clear_benchmark_history` asks `count()` first and returns early on 0,
    which is what a store with no readable copy answers -- but a locked
    primary beside a readable backup answers the backup's count, so the
    confirmation is shown and the clear is reached.
    """
    dialog, app = _history_dialog(tmp_path, [_stored_entry("a stored run")])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QtWidgets.QMessageBox.Yes),
    )
    path = dialog._benchmark_history_store._path

    with files_no_read_gets_past(path):
        dialog._clear_benchmark_history()
    app.processEvents()

    status = dialog.benchmark_status_label.text()
    assert "could not be read" in status
    assert dialog._benchmark_history_store.count() == 1
    assert not sorted(tmp_path.glob("*.corrupt.*"))
    _ = app
