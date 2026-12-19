"""Benchmark windows and column preferences survive a fresh dialog."""

import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from test_benchmark_results_ux import _dialog, _dispose, _stored_entry
from test_benchmark_transcript_ui import _entry, _run
from test_settings_dialog_general_ux import _AppFont

from stt_app.benchmark_ui_state import BenchmarkUIStateStore, WindowSize
from stt_app.settings_dialog_benchmark import BenchmarkResultsWindow


def test_window_sizes_and_layout_round_trip_through_a_fresh_store(tmp_path):
    path = tmp_path / "benchmark_ui_state.json"
    first = BenchmarkUIStateStore(path)
    first.save_window_size("run_window", WindowSize(814, 672, True))
    first.save_window_size("compare_window", WindowSize(970, 524, False))
    first.save_columns(("Model", "RTF"), {1: 152}, [1, 0])
    next_start = BenchmarkUIStateStore(path)
    assert next_start.window_size("run_window") == WindowSize(814, 672, True)
    assert next_start.window_size("compare_window") == WindowSize(970, 524, False)
    assert next_start.columns(("Model", "RTF")) == ({1: 152}, [1, 0])
    assert next_start.columns(("Model", "Load")) == ({}, [])
    assert next_start.columns(("RTF", "Model")) == ({}, [])
    next_start.clear_columns()
    assert BenchmarkUIStateStore(path).columns(("Model", "RTF")) == ({}, [])
    assert first.window_size("run_window") == WindowSize(814, 672, True)


@pytest.mark.parametrize(
    "corrupt",
    [
        b'{"a partially written file":',
        b"[]",
        b"\xff",
    ],
)
def test_corrupt_state_is_quarantined_and_new_preferences_persist(tmp_path, corrupt):
    state_dir = tmp_path / "benchmark_state"
    state_dir.mkdir()
    path = state_dir / "benchmark_ui_state.json"
    path.write_bytes(corrupt)
    store = BenchmarkUIStateStore(path)
    assert store.window_size("results_window") is None
    assert store.columns(("Model", "RTF")) == ({}, [])
    assert not path.exists()
    (quarantined,) = state_dir.glob("benchmark_ui_state.json.corrupt.*")
    assert quarantined.read_bytes() == corrupt
    store.save_window_size("results_window", WindowSize(900, 600, False))
    store.save_columns(("Model", "RTF"), {1: 246}, [1, 0])
    next_start = BenchmarkUIStateStore(path)
    assert next_start.window_size("results_window") == WindowSize(900, 600, False)
    assert next_start.columns(("Model", "RTF")) == ({1: 246}, [1, 0])


def test_one_invalid_window_does_not_discard_valid_columns(tmp_path):
    path = tmp_path / "layout.json"
    path.write_text(
        '{"results_window":{"width":9},"result_columns":'
        '{"widths":{"0":123},"order":[0],"identities":["A"]}}',
        encoding="utf-8",
    )
    store = BenchmarkUIStateStore(path)
    assert store.window_size("results_window") is None
    assert store.columns(("A",)) == ({0: 123}, [0])
    store.save_window_size("results_window", WindowSize(900, 600, False))
    assert store.window_size("results_window") == WindowSize(900, 600, False)
    assert store.columns(("A",)) == ({0: 123}, [0])


def test_unreadable_state_is_preserved_and_can_be_read_later(
    tmp_path, files_no_read_gets_past
):
    path = tmp_path / "benchmark_ui_state.json"
    store = BenchmarkUIStateStore(path)
    store.save_window_size("results_window", WindowSize(900, 600, False))
    with files_no_read_gets_past(path):
        assert store.window_size("results_window") is None
        store.save_window_size("results_window", WindowSize(1000, 700, False))
    assert store.window_size("results_window") == WindowSize(900, 600, False)


def test_a_size_that_cannot_fit_is_ignored_even_if_it_was_maximized():
    store = BenchmarkUIStateStore()
    store.save_window_size("results_window", WindowSize(1900, 500, True))
    screen_room = QtCore.QSize(1000, 720)
    window = BenchmarkResultsWindow(
        _stored_entry("sample"),
        export_entry=lambda _: None,
        run_again=lambda _: None,
        available_size=screen_room,
    )
    try:
        assert not window.isMaximized()
        assert window.size().boundedTo(screen_room) == window.size()
        assert window.width() != 1900
    finally:
        _dispose(window)


def test_the_results_window_restores_its_explicit_minimum_size():
    with _AppFont(13.5):
        screen_room = QtCore.QSize(1000, 720)
        store = BenchmarkUIStateStore()
        store.save_window_size("results_window", WindowSize(560, 400, False))
        window = BenchmarkResultsWindow(
            _stored_entry("sample"),
            export_entry=lambda _: None,
            run_again=lambda _: None,
            available_size=screen_room,
        )
        try:
            window.resize(940, 690)
            assert window.restore_remembered_size(screen_room)
            assert window.size() == window.minimumSize() == QtCore.QSize(560, 400)
        finally:
            _dispose(window)


def test_the_three_windows_restore_their_own_sizes_after_close():
    dialog, app = _dialog()
    entry = _entry([_run(1, "one"), _run(2, "two")])
    dialog._open_benchmark_window()
    dialog._open_benchmark_results_window(entry)
    results = dialog._benchmark_result_windows[entry.identity_key()]
    details = results.panel.details_view
    details.transcripts_table.header_check.click()
    details.open_transcript_comparison()
    compare = details.compare_window
    run = dialog.benchmark_window
    run_size = QtCore.QSize(700, 590).expandedTo(run.minimumSizeHint())
    results_size = QtCore.QSize(780, 500).expandedTo(results.minimumSizeHint())
    compare_size = QtCore.QSize(740, 410).expandedTo(compare.minimumSize())
    available = dialog._available_dialog_size()
    needed = run_size.expandedTo(results_size).expandedTo(compare_size)
    if needed != needed.boundedTo(available):
        _dispose(dialog)
        pytest.skip(
            f"The screen allows {available.width()}x{available.height()} px. "
            f"This test needs {needed.width()}x{needed.height()} px."
        )
    for window, size in (
        (run, run_size),
        (results, results_size),
        (compare, compare_size),
    ):
        window.resize(size)
    run.showMaximized()
    app.processEvents()
    compare.close_button.click()
    results.close_button.click()
    run.reject()
    _dispose(dialog)

    next_start, _ = _dialog()
    try:
        next_start._open_benchmark_window()
        next_start._open_benchmark_results_window(entry)
        next_results = next_start._benchmark_result_windows[entry.identity_key()]
        next_details = next_results.panel.details_view
        next_details.transcripts_table.header_check.click()
        next_details.open_transcript_comparison()
        app.processEvents()
        assert next_results.size() == results_size
        assert next_details.compare_window.size() == compare_size
        assert next_start.benchmark_window.isMaximized()
        next_start.benchmark_window.showNormal()
        app.processEvents()
        assert next_start.benchmark_window.size() == run_size
    finally:
        _dispose(next_start)


def test_arrangement_coalesces_writes_and_reset_works_from_keyboard(monkeypatch):
    dialog, app = _dialog()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    app.processEvents()
    table = dialog.benchmark_results_table
    header = table.horizontalHeader()
    initial_width = header.sectionSize(1)
    writes = []
    save_columns = BenchmarkUIStateStore.save_columns

    def observe(store, identities, widths, order):
        writes.append((widths.copy(), order.copy()))
        return save_columns(store, identities, widths, order)

    monkeypatch.setattr(BenchmarkUIStateStore, "save_columns", observe)
    header.moveSection(1, 0)
    for width in (330, 350, 370):
        header.resizeSection(1, width)
    assert writes == []
    QtTest.QTest.qWait(350)
    assert len(writes) == 1
    assert not dialog.has_unsaved_changes()
    dialog.tray_middle_click_checkbox.toggle()
    assert dialog.has_unsaved_changes()
    dialog._save()
    assert not dialog.has_unsaved_changes()
    next_start, _ = _dialog()
    try:
        other = next_start.benchmark_results_table.horizontalHeader()
        assert other.logicalIndex(0) == 1
        assert other.sectionSize(1) == 370
    finally:
        _dispose(next_start)

    dialog.raise_()
    dialog.activateWindow()
    table.setFocus()
    app.processEvents()
    QtTest.QTest.keyClick(table, QtCore.Qt.Key_F10, QtCore.Qt.ShiftModifier)
    app.processEvents()
    menu = QtWidgets.QApplication.activePopupWidget()
    assert isinstance(menu, QtWidgets.QMenu)
    reset = next(
        action for action in menu.actions() if action.text() == "Reset columns"
    )
    menu.setActiveAction(reset)
    QtTest.QTest.keyClick(menu, QtCore.Qt.Key_Return)
    assert header.logicalIndex(0) == 0
    assert header.sectionSize(1) == initial_width
    assert not dialog.has_unsaved_changes()
    _dispose(dialog)

    after_reset, _ = _dialog()
    try:
        header = after_reset.benchmark_results_table.horizontalHeader()
        assert header.logicalIndex(0) == 0
        assert header.sectionSize(1) == initial_width
    finally:
        _dispose(after_reset)


def test_results_panel_can_hide_after_qt_has_destroyed_its_save_timer():
    dialog, _ = _dialog()
    try:
        dialog._benchmark_results_column_layout._save_timer.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
        QtCore.QCoreApplication.sendEvent(
            dialog.benchmark_results_table, QtGui.QHideEvent()
        )
    finally:
        _dispose(dialog)


@pytest.mark.parametrize("retry_on_close", [True, False])
def test_a_locked_store_retries_column_changes_at_the_next_save_or_close(
    files_no_read_gets_past, retry_on_close
):
    entry = _stored_entry("sample")

    def open_results():
        return BenchmarkResultsWindow(
            entry, export_entry=lambda _: None, run_again=lambda _: None
        )

    window = open_results()
    header = window.panel.results_table.horizontalHeader()
    window.show()
    try:
        header.resizeSection(1, 350)
        window.panel._column_layout.flush()
        state = BenchmarkUIStateStore().path
        original = state.read_bytes()
        with files_no_read_gets_past(state):
            header.resizeSection(1, 600)
            QtTest.QTest.qWait(350)
            assert not window.panel._column_layout._save_timer.isActive()
        assert state.read_bytes() == original
        if not retry_on_close:
            header.resizeSection(1, 620)
            QtTest.QTest.qWait(350)
            assert state.read_bytes() != original
    finally:
        _dispose(window)

    fresh = open_results()
    try:
        assert fresh.panel.results_table.horizontalHeader().sectionSize(1) == (
            600 if retry_on_close else 620
        )
    finally:
        _dispose(fresh)
