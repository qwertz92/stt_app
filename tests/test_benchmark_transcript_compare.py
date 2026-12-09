"""Side-by-side benchmark transcripts: ticking, the Compare window, marks."""

from __future__ import annotations

import threading
from collections.abc import Callable
from time import monotonic

import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from test_benchmark_results_ux import _dialog
from test_benchmark_transcript_ui import _entry, _run
from test_settings_dialog_general_ux import _AppFont

import stt_app.benchmark_transcript_compare as compare_module
from stt_app.benchmark_history import BenchmarkHistoryEntry
from stt_app.benchmark_transcript_compare import (
    BASELINE_DIFFERENCE_BACKGROUND,
    COMPARE_HINT,
    COMPARE_NEEDS_TWO_HINT,
    COMPARE_READY_HINT,
    COMPARE_WINDOW_DEFAULT_SIZE,
    COMPARE_WINDOW_HINT,
    COMPARE_WINDOW_SCREEN_SHARE,
    DIFFERENCE_BACKGROUND,
    ComparedTranscript,
    TranscriptComparePane,
    TranscriptCompareWindow,
    compare_button_text,
    missing_marker_text,
)
from stt_app.dialog_style import DIALOG_STYLESHEET, DIALOG_TEXT_COLOR
from stt_app.local_benchmark import BenchmarkCase, BenchmarkRun
from stt_app.settings_dialog_benchmark import (
    BenchmarkResultsWindow,
    _BenchmarkDetailsView,
)


def _ignore(_entry: BenchmarkHistoryEntry) -> None:
    """Export and Run Again of a results window, unused here."""


def _app() -> QtWidgets.QApplication:
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _case(model: str, text: str, *, rtf: float = 0.05) -> BenchmarkCase:
    run = BenchmarkRun(
        run_index=1,
        seconds=1.25,
        audio_duration_seconds=25.0,
        real_time_factor=rtf,
        transcript_chars=len(text),
        transcript_words=len(text.split()),
        detected_language="de",
        language_probability=0.9,
        transcript=text,
    )
    return BenchmarkCase(
        model=model,
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.2,
        runs=[run],
    )


def _failed(model: str) -> BenchmarkCase:
    return BenchmarkCase(
        model=model,
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.0,
        runs=[],
        error="Model load failed: out of memory",
    )


def _stored(
    cases: list[BenchmarkCase], created_at: str = "2026-12-08T10:00:00Z"
) -> BenchmarkHistoryEntry:
    entry = _entry([_run(1, "unused")])
    entry.cases = cases
    entry.created_at = created_at
    return entry


def _view(cases: list[BenchmarkCase]) -> _BenchmarkDetailsView:
    _app()
    view = _BenchmarkDetailsView()
    view.set_entry(_stored(cases))
    return view


def _tick(view: _BenchmarkDetailsView, *rows: int) -> None:
    for row in rows:
        view.transcripts_table.check_item(row).setCheckState(QtCore.Qt.Checked)


def _untick(view: _BenchmarkDetailsView, *rows: int) -> None:
    for row in rows:
        view.transcripts_table.check_item(row).setCheckState(QtCore.Qt.Unchecked)


def _compare(view: _BenchmarkDetailsView) -> TranscriptComparePane:
    """Press Compare and return the window's pane."""
    view.compare_button.click()
    assert view.compare_window is not None
    pane = view.compare_window.pane
    _wait_for_comparisons(pane)
    return pane


def _background_at(view: QtWidgets.QPlainTextEdit, index: int) -> str:
    cursor = QtGui.QTextCursor(view.document())
    cursor.setPosition(index + 1)
    brush = cursor.charFormat().background()
    return brush.color().name() if brush.style() != QtCore.Qt.NoBrush else ""


def _underline_at(view: QtWidgets.QPlainTextEdit, index: int):
    cursor = QtGui.QTextCursor(view.document())
    cursor.setPosition(index + 1)
    return cursor.charFormat().underlineStyle()


def _wait_for(predicate: Callable[[], bool]) -> None:
    deadline = monotonic() + 3
    while not predicate() and monotonic() < deadline:
        QtTest.QTest.qWait(5)
    assert predicate()


def _wait_for_comparisons(pane: TranscriptComparePane) -> None:
    _wait_for(
        lambda: all(
            column.status not in ("", "Comparing...") for column in pane.columns
        )
    )


def _assert_unmarked(view: QtWidgets.QPlainTextEdit) -> None:
    block = view.document().firstBlock()
    while block.isValid():
        fragments = block.begin()
        while not fragments.atEnd():
            char_format = fragments.fragment().charFormat()
            assert char_format.background().style() == QtCore.Qt.NoBrush
            assert char_format.underlineStyle() == QtGui.QTextCharFormat.NoUnderline
            fragments += 1
        block = block.next()


_BASE = "Heute testen wir die Spracherkennung mit einem langen Satz."
_OTHER = "Heute testen wir die Sprach Erkennung mit Satz."
_THIRD = "heute testen wir die spracherkennung mit einem langen satz"


def test_rows_with_text_carry_a_visible_tick_box_and_the_others_say_why():
    view = _view(
        [
            _case("large-v3-turbo", _BASE),
            _failed("large-v3"),
            _case("parakeet-tdt-0.6b-v3", ""),
            _case("fluid-speech-pro", _THIRD),
        ]
    )
    table = view.transcripts_table

    assert table.check_item(0).checkState() == QtCore.Qt.Unchecked
    # A failed case has an inactive box and the reason in view.
    assert table.rowCount() == 4
    assert table.check_item(1) is None
    assert table.item(1, 3).text() == "Failed"
    assert table.item(1, 5).text() == "Failed: Model load failed: out of memory"
    check_column = table.horizontalHeader().logicalIndex(0)
    assert table.item(1, check_column).toolTip() == table.item(1, 5).text()
    assert table.check_item(2) is None
    assert table.item(2, 5).text() == "No transcript text is available for this run."
    table.selectRow(1)
    assert "out of memory" in view.transcript_text.toPlainText()
    # Two rows of four can be compared, so the hint invites it. It sits in
    # the action row under the History table too, so it names what it
    # compares and where the ticks are.
    assert view.compare_hint.text() == COMPARE_HINT
    assert "transcripts" in COMPARE_HINT.lower()
    assert "Transcripts tab" in COMPARE_HINT


def test_compare_is_disabled_until_two_rows_are_ticked_and_says_why():
    view = _view(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )
    button = view.compare_button

    assert button.text() == compare_button_text(0) == "Compare (0)..."
    assert button.isEnabled() is False
    assert button.toolTip() == view.compare_hint.text() == COMPARE_HINT
    _tick(view, 0)
    assert button.text() == "Compare (1)..."
    assert button.isEnabled() is False
    _tick(view, 1)
    assert button.text() == "Compare (2)..."
    assert button.isEnabled() is True
    # Enabled, the tooltip says what it does and the hint has nothing to add.
    assert button.toolTip() == COMPARE_READY_HINT
    assert view.compare_hint.text() == ""


def test_with_fewer_than_two_runs_with_text_the_hint_says_so():
    view = _view([_case("large-v3-turbo", _BASE), _failed("large-v3")])

    assert view.compare_hint.text() == COMPARE_NEEDS_TWO_HINT


def test_one_ticked_run_behaves_as_before():
    view = _view(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )

    _tick(view, 1)
    view.transcripts_table.selectRow(0)

    assert view.compare_window is None
    assert _BASE in view.transcript_text.toPlainText()


def test_two_ticked_runs_show_side_by_side_in_tick_order_with_their_figures():
    view = _view(
        [
            _case("large-v3-turbo", _BASE),
            _case("parakeet-tdt-0.6b-v3", _OTHER, rtf=0.0312),
            _case("fluid-speech-pro", _THIRD),
        ]
    )
    _tick(view, 1, 0)
    pane = _compare(view)

    assert pane.comparing is True
    assert pane.columns_area.isVisibleTo(view.compare_window)
    titles = [column.title_label.text() for column in pane.columns]
    assert titles == [
        "parakeet-tdt-0.6b-v3 · cpu · run 1",
        "large-v3-turbo · cpu · run 1",
    ]
    baseline, other = pane.columns
    assert baseline.figures_label.text() == "RTF 0.031 · 1.25s · 8 words"
    assert baseline.status_label.text() == "Baseline"
    assert not baseline.figures_label.geometry().intersects(
        baseline.status_label.geometry()
    )
    # The first ticked run is the baseline.
    assert pane.baseline_key == baseline.key
    assert baseline.status == "Baseline"
    assert other.view.toPlainText().startswith("Heute")
    view.close_transcript_comparison()


def test_the_open_window_follows_the_ticks():
    view = _view(
        [
            _case("large-v3-turbo", _BASE),
            _case("parakeet-tdt-0.6b-v3", _OTHER),
            _case("fluid-speech-pro", _THIRD),
        ]
    )
    _tick(view, 0, 1)
    pane = _compare(view)
    window = view.compare_window

    _tick(view, 2)
    assert len(pane.columns) == 3
    _untick(view, 0)
    assert [column.title_label.text() for column in pane.columns] == [
        "parakeet-tdt-0.6b-v3 · cpu · run 1",
        "fluid-speech-pro · cpu · run 1",
    ]
    # One tick left: the window stays and says what to do.
    _untick(view, 1)
    assert window.isVisible()
    assert pane.comparing is False
    assert pane.hint_label.isVisibleTo(window)
    assert pane.hint_label.text() == COMPARE_WINDOW_HINT
    assert not pane.columns_area.isVisibleTo(window)
    assert not pane.controls.isVisibleTo(window)
    view.close_transcript_comparison()


def test_a_second_click_raises_the_open_window():
    view = _view(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )
    _tick(view, 0, 1)
    _compare(view)
    first = view.compare_window
    first.close()

    _compare(view)
    _compare(view)

    assert view.compare_window is first
    assert first.isVisible()
    assert len(view.findChildren(TranscriptCompareWindow)) == 1
    view.close_transcript_comparison()


def test_another_run_closes_the_window_and_a_live_runs_finish_keeps_it():
    _app()
    view = _BenchmarkDetailsView()
    first, second = (
        _case("large-v3-turbo", _BASE),
        _case("parakeet-tdt-0.6b-v3", _OTHER),
    )
    view.set_live_results("running", [first, second])
    _tick(view, 0, 1)
    pane = _compare(view)
    window = view.compare_window

    # A finished case and the run's own end keep the window and the ticks.
    view.set_live_results("running", [first, second, _case("fluid-speech-pro", _THIRD)])
    view.set_entry(_stored([first, second, _case("fluid-speech-pro", _THIRD)]))
    assert window.isVisible()
    assert len(pane.columns) == 2
    assert window.windowTitle().startswith("Compare transcripts · Benchmark ")

    # Another run: closed, and its rows carry no ticks.
    view.set_entry(
        _stored(
            [
                _case("large-v3-turbo", "anders"),
                _case("parakeet-tdt-0.6b-v3", "auch anders"),
            ],
            created_at="2026-12-08T11:00:00Z",
        )
    )
    assert not window.isVisible()
    assert view.compare_button.isEnabled() is False


def test_closing_the_owner_closes_the_window():
    _app()
    entry = _stored(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )
    owner = BenchmarkResultsWindow(entry, export_entry=_ignore, run_again=_ignore)
    owner.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    owner.show()
    details = owner.panel.details_view
    _tick(details, 0, 1)
    _compare(details)
    window = details.compare_window
    assert window.isVisible()
    # It belongs to the owner, so it is destroyed with it.
    assert window.parent() is details

    owner.close()

    assert not window.isVisible()


def test_closing_the_settings_dialog_closes_the_window():
    dialog, app = _dialog()
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    panel = dialog.benchmark_results_panel
    panel.show_entry(
        _stored([_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)])
    )
    details = panel.details_view
    _tick(details, 0, 1)
    _compare(details)
    window = details.compare_window
    assert window.isVisible()

    dialog.close()
    app.processEvents()

    assert not window.isVisible()
    # Deleted here, not by a garbage collection during a later test.
    dialog.deleteLater()
    app.processEvents()


def test_escape_on_the_results_window_closes_the_window():
    """Escape rejects the results window: a dialog hides itself without a
    Close event, so only the owner's Hide can close the comparison."""
    _app()
    entry = _stored(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )
    owner = BenchmarkResultsWindow(entry, export_entry=_ignore, run_again=_ignore)
    owner.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    owner.show()
    details = owner.panel.details_view
    _tick(details, 0, 1)
    _compare(details)
    window = details.compare_window
    assert window.isVisible()

    QtTest.QTest.keyClick(owner, QtCore.Qt.Key_Escape)
    _app().processEvents()

    assert not owner.isVisible()
    assert not window.isVisible()
    owner.deleteLater()
    _app().processEvents()


def _counting_comparisons(monkeypatch) -> list[tuple[str, str, bool]]:
    """Record every pair the pane has compared, in order."""
    calls: list[tuple[str, str, bool]] = []
    original = compare_module.compare_to_baseline

    def counted(baseline: str, other: str, *, exact: bool = False):
        calls.append((baseline, other, exact))
        return original(baseline, other, exact=exact)

    monkeypatch.setattr(compare_module, "compare_to_baseline", counted)
    return calls


def test_a_closed_window_is_brought_up_to_date_only_when_it_opens(monkeypatch):
    calls = _counting_comparisons(monkeypatch)
    view = _view(
        [
            _case("large-v3-turbo", _BASE),
            _case("parakeet-tdt-0.6b-v3", _OTHER),
            _case("fluid-speech-pro", _THIRD),
        ]
    )
    _tick(view, 0, 1)
    pane = _compare(view)
    view.compare_window.close()
    calls.clear()

    _tick(view, 2)
    _untick(view, 1)
    _tick(view, 1)

    assert calls == []
    _compare(view)
    assert [column.title_label.text() for column in pane.columns] == [
        "large-v3-turbo · cpu · run 1",
        "fluid-speech-pro · cpu · run 1",
        "parakeet-tdt-0.6b-v3 · cpu · run 1",
    ]
    assert pane.columns[0].status == "Baseline"
    assert pane.columns[2].status == "4 words differ from the baseline"
    view.close_transcript_comparison()


def _compared(*texts: str) -> list[ComparedTranscript]:
    return [
        ComparedTranscript(
            key=f"run-{index}", title=f"model-{index}", figures="RTF 0.1", text=text
        )
        for index, text in enumerate(texts)
    ]


def test_each_pair_is_compared_once(monkeypatch):
    calls = _counting_comparisons(monkeypatch)
    pane = TranscriptComparePane()
    runs = _compared(_BASE, _OTHER, _THIRD)

    pane.set_transcripts(runs, 3)
    _wait_for_comparisons(pane)
    assert len(calls) == 2
    pane.baseline_combo.setCurrentIndex(1)
    _wait_for_comparisons(pane)
    assert len(calls) == 4
    pane.baseline_combo.setCurrentIndex(0)
    pane.ignore_case_checkbox.setChecked(False)
    _wait_for_comparisons(pane)
    assert len(calls) == 6
    pane.ignore_case_checkbox.setChecked(True)
    # A cached pair takes effect before Qt delivers another event.
    assert pane.columns[1].status == "4 words differ from the baseline"
    pane.highlight_checkbox.setChecked(False)
    pane.highlight_checkbox.setChecked(True)
    # Unticking and ticking a run again compares nothing either.
    pane.set_transcripts(runs[:2], 3)
    pane.set_transcripts(runs, 3)

    assert len(calls) == 6
    assert len(set(calls)) == 6


def test_the_comparison_cache_is_bounded(monkeypatch):
    calls = _counting_comparisons(monkeypatch)
    pane = TranscriptComparePane()
    limit = compare_module.COMPARISON_CACHE_LIMIT
    for index in range(limit + 5):
        pane.set_transcripts(_compared(_BASE, f"{_OTHER} {index}"), 2)
        _wait_for_comparisons(pane)

    assert len(pane._comparisons) == limit
    # A recent pair is kept, the oldest was dropped.
    pane.set_transcripts(_compared(_BASE, f"{_OTHER} {limit + 3}"), 2)
    assert len(calls) == limit + 5
    pane.set_transcripts(_compared(_BASE, f"{_OTHER} 0"), 2)
    _wait_for_comparisons(pane)
    assert len(calls) == limit + 6


def test_the_controls_are_reachable_by_keyboard():
    pane = TranscriptComparePane()
    for widget in (
        pane.baseline_combo,
        pane.highlight_checkbox,
        pane.ignore_case_checkbox,
    ):
        assert widget.focusPolicy() & QtCore.Qt.TabFocus, widget


def test_space_ticks_the_current_row_from_any_cell():
    _app()
    view = _view(
        [
            _case("large-v3-turbo", _BASE),
            _case("parakeet-tdt-0.6b-v3", _OTHER),
            _failed("large-v3"),
        ]
    )
    view.show()
    table = view.transcripts_table
    view.setCurrentIndex(1)
    table.setFocus()
    for row, column in ((0, 0), (1, 5)):
        table.setCurrentCell(row, column)
        QtTest.QTest.keyClick(table, QtCore.Qt.Key_Space)

    assert table.check_item(0).checkState() == QtCore.Qt.Checked
    assert table.check_item(1).checkState() == QtCore.Qt.Checked
    assert view.compare_button.isEnabled() is True
    # Space again unticks, from another cell of the row.
    table.setCurrentCell(1, 3)
    QtTest.QTest.keyClick(table, QtCore.Qt.Key_Space)
    assert table.check_item(1).checkState() == QtCore.Qt.Unchecked
    # Space leaves a row without text unavailable.
    table.setCurrentCell(2, 4)
    QtTest.QTest.keyClick(table, QtCore.Qt.Key_Space)
    assert table.check_item(2) is None
    assert view.compare_button.text() == "Compare (1)..."
    view.hide()


def test_changed_and_missing_words_are_marked_and_counted():
    view = _view(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )
    _tick(view, 0, 1)
    baseline, other = _compare(view).columns

    # "Spracherkennung" became two words; "einem langen" were dropped.
    assert other.status == "4 words differ from the baseline"
    shown = other.view.toPlainText()
    assert missing_marker_text(2) in shown
    for word in ("Sprach", "Erkennung"):
        index = shown.index(word)
        assert _background_at(other.view, index) == DIFFERENCE_BACKGROUND
        assert _underline_at(other.view, index) == QtGui.QTextCharFormat.SingleUnderline
    assert _background_at(other.view, shown.index("Heute")) == ""
    # The baseline marks, lighter and dotted, what the other column changed.
    base_text = baseline.view.toPlainText()
    for word in ("Spracherkennung", "einem", "langen"):
        index = base_text.index(word)
        assert _background_at(baseline.view, index) == BASELINE_DIFFERENCE_BACKGROUND
        assert _underline_at(baseline.view, index) == QtGui.QTextCharFormat.DotLine
    assert _background_at(baseline.view, base_text.index("Satz")) == ""
    view.close_transcript_comparison()


def test_highlighting_can_be_switched_off_and_the_counts_stay():
    view = _view(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )
    _tick(view, 0, 1)
    pane = _compare(view)
    other = pane.columns[1]

    pane.highlight_checkbox.setChecked(False)

    assert other.view.toPlainText() == _OTHER
    assert _background_at(other.view, _OTHER.index("Sprach")) == ""
    assert other.status == "4 words differ from the baseline"

    pane.highlight_checkbox.setChecked(True)
    assert missing_marker_text(2) in other.view.toPlainText()
    view.close_transcript_comparison()


def test_switching_highlights_off_clears_the_format_after_marking_the_first_word():
    pane = TranscriptComparePane()
    pane.set_transcripts(
        _compared("first line\nmore text", "changed line\nmore text"), 2
    )
    _wait_for(lambda: pane.columns[1].status == "1 word differs from the baseline")
    assert _background_at(pane.columns[0].view, 0) == BASELINE_DIFFERENCE_BACKGROUND
    assert _background_at(pane.columns[1].view, 0) == DIFFERENCE_BACKGROUND

    pane.highlight_checkbox.setChecked(False)

    for column in pane.columns:
        assert column.view.toPlainText() == column.transcript.text
        _assert_unmarked(column.view)


def test_the_previous_baseline_loses_all_marks_when_it_equals_the_new_baseline():
    pane = TranscriptComparePane()
    pane.set_transcripts(_compared("first line", "changed line", "first line"), 3)
    _wait_for(lambda: pane.columns[1].status == "1 word differs from the baseline")
    previous = pane.columns[0]
    assert _underline_at(previous.view, 0) == QtGui.QTextCharFormat.DotLine

    pane.baseline_combo.setCurrentIndex(2)
    _wait_for(lambda: previous.status == "No words differ from the baseline")

    _assert_unmarked(previous.view)


def test_slow_comparison_leaves_qt_responsive_and_drops_an_outdated_result(monkeypatch):
    original = compare_module.compare_to_baseline
    gui_thread = threading.current_thread()
    started = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]

    def blocked(baseline, other, *, exact=False):
        assert threading.current_thread() is not gui_thread
        assert threading.current_thread().daemon
        pair = int(baseline == "changed line")
        started[pair].set()
        assert release[pair].wait(4)
        return original(baseline, other, exact=exact)

    monkeypatch.setattr(compare_module, "compare_to_baseline", blocked)
    owner = QtWidgets.QWidget()
    window = TranscriptCompareWindow(owner)
    window.show()
    pane = window.pane
    try:
        pane.set_transcripts(_compared("first line", "changed line"), 2)
        _wait_for(started[0].is_set)
        heartbeat = []
        QtCore.QTimer.singleShot(0, lambda: heartbeat.append(True))
        _wait_for(lambda: pane.columns[1].status == "Comparing...")
        assert heartbeat == [True]
        _assert_unmarked(pane.columns[1].view)

        pane.baseline_combo.setCurrentIndex(1)
        release[0].set()
        _wait_for(started[1].is_set)
        _wait_for(lambda: pane.columns[0].status == "Comparing...")
        assert pane.columns[1].status == "Baseline"
        for column in pane.columns:
            assert column.view.toPlainText() == column.transcript.text
            _assert_unmarked(column.view)

        assert window.close()
        assert not window.isVisible()
        window.show()
        _wait_for(lambda: pane.columns[0].status == "Comparing...")
        release[1].set()
        _wait_for(lambda: pane.columns[0].status == "1 word differs from the baseline")
        assert _background_at(pane.columns[0].view, 0) == DIFFERENCE_BACKGROUND
        assert _background_at(pane.columns[1].view, 0) == BASELINE_DIFFERENCE_BACKGROUND
    finally:
        for event in release:
            event.set()
        window.close()


def test_a_fast_comparison_does_not_flash_the_pending_status(monkeypatch):
    statuses = []
    set_status = compare_module._CompareColumn.set_status

    def record_status(column, status):
        statuses.append(status)
        set_status(column, status)

    monkeypatch.setattr(compare_module._CompareColumn, "set_status", record_status)
    pane = TranscriptComparePane()
    pane.set_transcripts(_compared("first line", "changed line"), 2)
    _wait_for_comparisons(pane)
    assert "1 word differs from the baseline" in statuses
    assert "Comparing..." not in statuses


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
@pytest.mark.parametrize("column_count", [2, 8])
def test_comparison_status_does_not_move_the_transcript_views(
    monkeypatch, point_size, column_count
):
    original = compare_module.compare_to_baseline
    release = threading.Event()

    def blocked(baseline, other, *, exact=False):
        assert release.wait(5)
        return original(baseline, other, exact=exact)

    monkeypatch.setattr(compare_module, "compare_to_baseline", blocked)
    monkeypatch.setattr(compare_module, "_PENDING_DELAY_MS", 250)
    with _AppFont(point_size):
        owner = QtWidgets.QWidget()
        window = TranscriptCompareWindow(owner)
        window.resize(window.minimumWidth() if column_count == 2 else 1100, 720)
        pane = window.pane
        runs = [
            ComparedTranscript(
                str(index),
                f"Model {index} · run 2",
                "RTF 0.050 · 1.25s · 691 words",
                "first line" if index == 0 else "changed line",
            )
            for index in range(column_count)
        ]
        try:
            pane.set_transcripts(runs, column_count)
            window.show()
            opening = [_geometry(column.view, window) for column in pane.columns]
            QtTest.QTest.qWait(20)
            assert pane.columns[1].status == ""
            before = [_geometry(column.view, window) for column in pane.columns]

            _wait_for(lambda: pane.columns[1].status == "Comparing...")
            QtTest.QTest.qWait(20)
            pending = [_geometry(column.view, window) for column in pane.columns]

            release.set()
            _wait_for_comparisons(pane)
            QtTest.QTest.qWait(20)
            finished = [_geometry(column.view, window) for column in pane.columns]
            assert opening == before == pending == finished
        finally:
            release.set()
            window.close()


def test_a_refused_comparison_thread_leaves_plain_text_and_an_error(monkeypatch):
    def refused(_thread):
        raise MemoryError("no room for a comparison thread")

    monkeypatch.setattr(threading.Thread, "start", refused)
    pane = TranscriptComparePane()
    pane.set_transcripts(_compared("first line", "changed line"), 2)

    other = pane.columns[1]
    assert other.status == "Comparison failed"
    assert other.view.toPlainText() == "changed line"
    _assert_unmarked(other.view)


def test_case_and_punctuation_are_ignored_until_the_comparison_is_made_exact():
    view = _view([_case("large-v3-turbo", _BASE), _case("fluid-speech-pro", _THIRD)])
    _tick(view, 0, 1)
    pane = _compare(view)
    other = pane.columns[1]

    assert pane.ignore_case_checkbox.isChecked() is True
    assert other.status == "No words differ from the baseline"

    pane.ignore_case_checkbox.setChecked(False)
    _wait_for_comparisons(pane)

    # "heute", "spracherkennung" and "satz" against "Heute",
    # "Spracherkennung" and "Satz.".
    assert other.status == "3 words differ from the baseline"
    view.close_transcript_comparison()


def test_the_baseline_can_be_changed():
    view = _view(
        [
            _case("large-v3-turbo", _BASE),
            _case("parakeet-tdt-0.6b-v3", _OTHER),
            _case("fluid-speech-pro", _THIRD),
        ]
    )
    _tick(view, 0, 1, 2)
    pane = _compare(view)
    assert pane.baseline_combo.count() == 3

    pane.baseline_combo.setCurrentIndex(1)
    _wait_for_comparisons(pane)

    assert pane.baseline_key == pane.columns[1].key
    assert pane.columns[1].status == "Baseline"
    assert pane.columns[0].status == "4 words differ from the baseline"
    assert pane.columns[2].status == "4 words differ from the baseline"
    view.close_transcript_comparison()


def test_a_copy_leaves_the_markers_out():
    view = _view(
        [_case("large-v3-turbo", _BASE), _case("parakeet-tdt-0.6b-v3", _OTHER)]
    )
    _tick(view, 0, 1)
    other = _compare(view).columns[1].view
    assert other.toPlainText() != _OTHER  # the marker is in the document

    other.selectAll()
    copied = other.createMimeDataFromSelection().text()

    assert copied == _OTHER
    # A part of the text, starting inside the marker, copies the words only.
    marker = other.toPlainText().index("[")
    cursor = other.textCursor()
    cursor.setPosition(marker + 1)
    cursor.setPosition(len(other.toPlainText()), QtGui.QTextCursor.KeepAnchor)
    other.setTextCursor(cursor)
    assert other.createMimeDataFromSelection().text() == "Satz."
    view.close_transcript_comparison()


# Characters outside the Basic Multilingual Plane take two document positions
# (UTF-16) but are one character of a Python string.
_EMOJI = chr(0x1F600)
_CJK_EXTENSION_B = chr(0x20000)


def test_a_finished_comparison_keeps_text_selected_while_it_was_pending(monkeypatch):
    original = compare_module.compare_to_baseline
    release = threading.Event()

    def blocked(baseline, other, *, exact=False):
        assert release.wait(5)
        return original(baseline, other, exact=exact)

    monkeypatch.setattr(compare_module, "compare_to_baseline", blocked)
    pane = TranscriptComparePane()
    text = f"eins drei {_EMOJI} vier"
    try:
        pane.set_transcripts(_compared(f"eins zwei drei {_EMOJI} vier", text), 2)
        other = pane.columns[1]
        assert (
            _select(other.view, text.index("drei"), len(text)) == f"drei {_EMOJI} vier"
        )

        release.set()
        _wait_for_comparisons(pane)

        assert missing_marker_text(1) in other.view.toPlainText()
        assert other.view.createMimeDataFromSelection().text() == f"drei {_EMOJI} vier"
        pane.highlight_checkbox.setChecked(False)
        assert other.view.toPlainText() == text
        assert other.view.createMimeDataFromSelection().text() == f"drei {_EMOJI} vier"
    finally:
        release.set()


def _select(view: QtWidgets.QPlainTextEdit, start: int, end: int) -> str:
    """Copy the shown text's characters ``start`` to ``end``."""
    shown = view.toPlainText()

    def position(index: int) -> int:
        return len(shown[:index].encode("utf-16-le")) // 2

    cursor = view.textCursor()
    cursor.setPosition(position(start))
    cursor.setPosition(position(end), QtGui.QTextCursor.KeepAnchor)
    view.setTextCursor(cursor)
    return view.createMimeDataFromSelection().text()


@pytest.mark.parametrize("wide", [_EMOJI, _CJK_EXTENSION_B])
def test_a_copy_counts_wide_characters_before_and_after_a_marker(wide: str):
    _app()
    pane = TranscriptComparePane()
    before = f"{wide} eins drei vier"
    after = f"eins drei {wide} vier"
    pane.set_transcripts(
        _compared(f"{wide} eins zwei drei vier", before),
        2,
    )
    _wait_for_comparisons(pane)
    view = pane.columns[1].view
    shown = view.toPlainText()
    assert shown == f"{wide} eins {missing_marker_text(1)} drei vier"

    view.selectAll()
    assert view.createMimeDataFromSelection().text() == before
    marker = shown.index("[")
    assert _select(view, 0, marker) == f"{wide} eins "
    assert _select(view, marker + 1, len(shown)) == "drei vier"
    assert _select(view, 0, 1) == wide

    pane.set_transcripts(_compared(f"eins zwei drei {wide} vier", after), 2)
    _wait_for_comparisons(pane)
    view = pane.columns[1].view
    shown = view.toPlainText()
    assert shown == f"eins {missing_marker_text(1)} drei {wide} vier"
    view.selectAll()
    assert view.createMimeDataFromSelection().text() == after
    marker = shown.index("[")
    assert _select(view, marker + 1, shown.index(wide) + 1) == f"drei {wide}"
    assert _select(view, shown.index(wide), len(shown)) == f"{wide} vier"


def test_the_columns_scroll_together():
    long_base = "\n".join(f"Line-{index} baseline-{index}." for index in range(300))
    long_other = "\n".join(f"Line-{index} alternative-{index}." for index in range(400))
    wrapped = "\n".join(
        f"Line-{index} alternative-{index} continuation-{index}-long-enough-to-wrap."
        for index in range(350)
    )
    view = _view(
        [
            _case(f"model-{index}", text)
            for index, text in enumerate([long_base, wrapped] + [long_other] * 6)
        ]
    )
    _tick(view, *range(8))
    window = view.compare_window = TranscriptCompareWindow(view)
    window.resize(1100, 720)
    pane = _compare(view)
    QtTest.QTest.qWait(20)
    first, *others = (column.view for column in pane.columns)
    assert first.verticalScrollBar().maximum() > 0
    viewport = pane.columns_area.viewport()
    assert (
        others[-1].mapTo(viewport, QtCore.QPoint()).y()
        > first.mapTo(viewport, QtCore.QPoint()).y()
    )

    first.verticalScrollBar().setValue(first.verticalScrollBar().maximum() // 2)

    def assert_scroll_shares(expected):
        bars = [editor.verticalScrollBar() for editor in (first, *others)]
        _wait_for(
            lambda: all(
                abs(bar.value() / bar.maximum() - expected) < 0.02 for bar in bars
            )
        )

    assert_scroll_shares(0.5)
    window.resize(window.minimumSize())
    _wait_for(lambda: len(pane._row_sizes) > 2)
    assert_scroll_shares(0.5)
    source = others[-1].verticalScrollBar()
    # A range update can still be queued when the reader moves the slider.
    pane._scroll_restore.start()
    source.setSliderPosition(round(0.6 * source.maximum()))
    QtTest.QTest.qWait(20)
    assert_scroll_shares(0.6)
    pane._scroll_restore.start()
    before_key_press = source.value()
    QtTest.QTest.keyClick(others[-1], QtCore.Qt.Key_PageDown)
    assert source.value() != before_key_press
    keyboard_share = source.value() / source.maximum()
    QtTest.QTest.qWait(20)
    assert_scroll_shares(keyboard_share)
    view.close_transcript_comparison()


def _column_rows(pane: TranscriptComparePane) -> list[int]:
    viewport = pane.columns_area.viewport()
    rows: dict[int, list[int]] = {}
    heights = []
    for column in pane.columns:
        heading = column.title_label.mapTo(viewport, QtCore.QPoint())
        rows.setdefault(heading.y(), []).append(heading.x())
        top_left = column.view.mapTo(viewport, QtCore.QPoint())
        assert 0 <= top_left.x() <= viewport.width() - column.view.width()
        assert column.view.width() >= pane.column_minimum_width()
        lines = column.view.fontMetrics().lineSpacing()
        assert column.view.viewport().height() >= 6 * lines
        heights.append(top_left.y() + column.view.height() - heading.y())
    assert max(heights) - min(heights) <= 1
    assert list(rows) == sorted(rows)
    assert all(xs == sorted(set(xs)) for xs in rows.values())
    assert pane.columns_area.horizontalScrollBar().maximum() == 0
    assert not pane.columns_area.horizontalScrollBar().isVisible()
    return [len(row) for row in rows.values()]


@pytest.mark.pixel_exact
def test_columns_wrap_in_balanced_rows_and_reflow_with_the_window():
    with _AppFont(9.0) as app:
        cases = [_case(f"model-{index}", _BASE) for index in range(7)]
        cases.append(_case("Custom model with a longer descriptive name", _BASE))
        view = _view(cases)
        _tick(view, 0, 1)
        pane = _compare(view)
        window = view.compare_window
        window.resize(1100, 720)
        app.processEvents()
        assert _column_rows(pane) == [2]

        _tick(view, *range(2, 8))
        _wait_for_comparisons(pane)
        app.processEvents()
        assert _column_rows(pane) == [4, 4]

        window.resize(window.minimumSize())
        QtTest.QTest.qWait(20)
        app.processEvents()
        narrow_rows = _column_rows(pane)
        assert len(narrow_rows) > 2
        assert max(narrow_rows) - min(narrow_rows) <= 1
        assert pane.columns_area.verticalScrollBar().maximum() > 0
        view.close_transcript_comparison()


def test_ticks_survive_a_live_case_and_the_runs_finish():
    _app()
    view = _BenchmarkDetailsView()
    first, second = (
        _case("large-v3-turbo", _BASE),
        _case("parakeet-tdt-0.6b-v3", _OTHER),
    )
    view.set_live_results("running", [first, second])
    _tick(view, 0, 1)

    view.set_live_results("running", [first, second, _case("fluid-speech-pro", _THIRD)])
    assert view.compare_button.text() == "Compare (2)..."
    view.set_entry(_stored([first, second, _case("fluid-speech-pro", _THIRD)]))
    assert view.compare_button.text() == "Compare (2)..."

    # Another run whose rows carry the same keys but other text: no ticks.
    view.set_entry(
        _stored(
            [
                _case("large-v3-turbo", "anders"),
                _case("parakeet-tdt-0.6b-v3", "auch anders"),
            ]
        )
    )
    assert view.compare_button.text() == "Compare (0)..."


def _relative_luminance(color: str) -> float:
    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    qcolor = QtGui.QColor(color)
    return (
        0.2126 * channel(qcolor.red())
        + 0.7152 * channel(qcolor.green())
        + 0.0722 * channel(qcolor.blue())
    )


def _contrast(first: str, second: str) -> float:
    lighter, darker = sorted(
        (_relative_luminance(first), _relative_luminance(second)), reverse=True
    )
    return (lighter + 0.05) / (darker + 0.05)


def test_the_marks_keep_the_dialog_text_readable():
    assert f"color: {DIALOG_TEXT_COLOR};" in DIALOG_STYLESHEET
    assert _contrast(DIALOG_TEXT_COLOR, DIFFERENCE_BACKGROUND) >= 4.5
    assert _contrast(DIALOG_TEXT_COLOR, BASELINE_DIFFERENCE_BACKGROUND) >= 4.5
    # The two tones are told apart by the underline too, not by hue alone.
    assert DIFFERENCE_BACKGROUND != BASELINE_DIFFERENCE_BACKGROUND


def _inside(widget: QtWidgets.QWidget, ancestor: QtWidgets.QWidget) -> bool:
    top_left = widget.mapTo(ancestor, QtCore.QPoint())
    return (
        top_left.x() >= 0
        and top_left.y() >= 0
        and top_left.x() + widget.width() <= ancestor.width()
        and top_left.y() + widget.height() <= ancestor.height()
    )


_LONG = " ".join([_BASE] * 60)


def _four_cases() -> list[BenchmarkCase]:
    return [
        _case("granite-5.0-470m-turboctc-multi", _LONG),
        _case("parakeet-tdt-0.6b-v3", _LONG.replace("Satz", "Saatz")),
        _case("fluid-speech-pro", _THIRD),
        _case("large-v3-turbo", _BASE),
    ]


def _expected_default_size(window: TranscriptCompareWindow) -> QtCore.QSize:
    available = window.screen().availableSize()
    share = QtCore.QSize(
        int(available.width() * COMPARE_WINDOW_SCREEN_SHARE),
        int(available.height() * COMPARE_WINDOW_SCREEN_SHARE),
    )
    return (
        QtCore.QSize(COMPARE_WINDOW_DEFAULT_SIZE)
        .boundedTo(share)
        .expandedTo(window.minimumSize())
    )


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_compare_window_gives_each_text_room(point_size: float):
    """At its default size two columns show at least 15 lines each, and three
    stay 30 characters wide. At its minimum size two whole columns, the
    controls and six lines of text fit."""
    with _AppFont(point_size) as app:
        view = _view(_four_cases())
        _tick(view, 0, 1)
        pane = _compare(view)
        window = view.compare_window
        QtTest.QTest.qWait(50)
        app.processEvents()

        assert window.size() == _expected_default_size(window)
        area = pane.columns_area
        assert area.verticalScrollBar().maximum() == 0
        if window.width() >= COMPARE_WINDOW_DEFAULT_SIZE.width():
            assert (
                pane.legend_label.fontMetrics().horizontalAdvance(
                    pane.legend_label.text()
                )
                <= pane.legend_label.contentsRect().width()
            )
        for column in pane.columns:
            line = column.view.fontMetrics().lineSpacing()
            assert column.view.viewport().height() >= 15 * line, (
                column.view.viewport().height(),
                line,
            )
        for control in (
            pane.baseline_combo,
            pane.highlight_checkbox,
            pane.ignore_case_checkbox,
            window.close_button,
        ):
            assert control.isVisible()
            assert _inside(control, window), control

        _tick(view, 2)
        _wait_for_comparisons(pane)
        minimum = pane.column_minimum_width()
        assert len(pane.columns) == 3
        assert all(column.view.width() >= minimum for column in pane.columns)
        assert area.horizontalScrollBar().maximum() == 0

        _untick(view, 2)
        window.resize(window.minimumSize())
        QtTest.QTest.qWait(50)
        app.processEvents()
        assert area.horizontalScrollBar().maximum() == 0
        for checkbox in (pane.highlight_checkbox, pane.ignore_case_checkbox):
            assert checkbox.width() >= checkbox.sizeHint().width(), checkbox.text()
            assert _inside(checkbox, window)
        line = pane.columns[0].view.fontMetrics().lineSpacing()
        for column in pane.columns:
            assert column.view.width() >= minimum
            assert column.view.viewport().height() >= 6 * line
        view.close_transcript_comparison()


def _thirteen_cases() -> list[BenchmarkCase]:
    """Thirteen rows with text: a two-digit count on the Compare button."""
    texts = (_BASE, _OTHER, _THIRD)
    return [_case("large-v3-turbo", texts[index % 3]) for index in range(13)]


def _owner_and_details(place: str, cases: list[BenchmarkCase] | None = None):
    """The Settings dialog's Benchmark tab or a results window, shown at its
    default size on the Transcripts tab; returns (window, details view)."""
    entry = _stored(cases or _four_cases())
    if place == "window":
        window = BenchmarkResultsWindow(entry, export_entry=_ignore, run_again=_ignore)
        details = window.panel.details_view
    else:
        window, _ = _dialog()
        window.tabs.setCurrentIndex(window._benchmark_tab_index)
        window.benchmark_results_panel.show_entry(entry)
        details = window.benchmark_results_panel.details_view
    window.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    details.setCurrentIndex(1)
    window.show()
    QtTest.QTest.qWait(50)
    _app().processEvents()
    return window, details


def _geometry(widget: QtWidgets.QWidget, ancestor: QtWidgets.QWidget):
    return widget.mapTo(ancestor, QtCore.QPoint()), widget.size()


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
@pytest.mark.parametrize("place", ["settings", "window"])
def test_ticking_moves_nothing_in_the_transcripts_tab(
    point_size: float, place: str, monkeypatch
):
    # Give this geometry test a fixed inventory without a filesystem scan.
    monkeypatch.setattr("stt_app.settings_dialog._scan_cached_models", lambda _dir: [])
    with _AppFont(point_size) as app:
        window, details = _owner_and_details(place, _thirteen_cases())
        button = details.compare_button
        # In the owner's action row under the results, beside its hint.
        assert button.isVisible() and details.compare_hint.isVisible()
        assert not details.isAncestorOf(button)
        assert (
            button.mapTo(window, QtCore.QPoint()).y()
            > details.mapTo(window, QtCore.QPoint()).y() + details.height()
        )
        assert button.parentWidget() is details.compare_hint.parentWidget()
        watched = (button, details.transcripts_table)
        before = [_geometry(widget, window) for widget in watched]

        # 0 to 13 ticks: "Compare (0)..." to "Compare (13)...", in the
        # Settings dialog's style sheet as well.
        for row in range(13):
            _tick(details, row)
            app.processEvents()
            assert [_geometry(widget, window) for widget in watched] == before, row

        assert details.compare_button.isEnabled() is True
        assert details.compare_window is None
        window.close()
        window.deleteLater()
        app.processEvents()
