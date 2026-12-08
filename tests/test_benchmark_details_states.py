"""What the Results "Details" overview says in each state of a run."""

from __future__ import annotations

import math

from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from test_benchmark_run_progress import _armed_dialog, _case, _dialog, _options
from test_settings_dialog_general_ux import _AppFont

from stt_app.benchmark_environment import BenchmarkEnvironment, framework_groups
from stt_app.benchmark_history import BenchmarkHistoryEntry
from stt_app.local_benchmark import BenchmarkCancelled
from stt_app.settings_dialog_benchmark import (
    _benchmark_created_label,
    _BenchmarkDetailsView,
    _breakable_display_text,
)


def _overview(dialog) -> dict[str, str]:
    table = dialog.benchmark_summary_text.overview_table
    return {
        table.item(row, 0).text(): table.item(row, 1).text()
        for row in range(table.rowCount())
    }


def test_the_details_overview_shows_the_recorded_time_as_the_history_list_does(
    tmp_path,
):
    """The History list read "2026-10-03 22:27" (local) and the Details
    overview of the same run "2026-10-03T20:27:07+00:00" (UTC): two hours
    apart for one run, in two formats."""
    dialog, app = _dialog(tmp_path, ["large-v3-turbo"])
    entry = BenchmarkHistoryEntry.new(
        status="completed",
        summary="Benchmark summary:\nlarge-v3-turbo",
        options=_options(["large-v3-turbo"]),
        cases=[_case("large-v3-turbo", "cpu")],
        environment=BenchmarkEnvironment(),
    )

    dialog.benchmark_results_panel.show_entry(entry)

    assert _overview(dialog)["Recorded"] == _benchmark_created_label(entry.created_at)
    _ = app


def test_a_starting_run_reads_running_in_the_overview(monkeypatch, tmp_path):
    """The whole multi-line text summary went into the one Status cell, which
    shows its first line: "No benchmark results available." for a run that
    had just started."""
    seen: list[dict[str, str]] = []

    def _fake_run(**kwargs):
        seen.append(_overview(dialog))
        return [_case("large-v3-turbo", "cpu")]

    monkeypatch.setattr("stt_app.settings_dialog.run_benchmark_cases", _fake_run)
    dialog, app = _armed_dialog(monkeypatch, tmp_path, ["large-v3-turbo"])

    dialog._run_local_benchmark()

    assert seen, "the fake runner was not reached"
    assert seen[0]["Status"] == "Running"
    assert seen[0]["Completed cases"] == "0"
    for value in seen[0].values():
        assert "\n" not in value, value
    _ = app


def test_a_run_canceled_before_any_case_says_so_in_the_overview(monkeypatch, tmp_path):
    def _fake_run(**kwargs):
        raise BenchmarkCancelled("canceled")

    monkeypatch.setattr("stt_app.settings_dialog.run_benchmark_cases", _fake_run)
    dialog, app = _armed_dialog(monkeypatch, tmp_path, ["large-v3-turbo"])

    dialog._run_local_benchmark()
    app.processEvents()

    overview = _overview(dialog)
    assert overview["Status"] == "Canceled"
    assert overview["Result"] == "No case finished. Nothing was saved."
    for value in overview.values():
        assert "\n" not in value, value
    # The text summary is still what the view holds as its plain text.
    assert "Benchmark details:" in dialog.benchmark_summary_text.toPlainText()
    _ = app


# What a run recorded under stt_app 0.6.0 (the owner's run of 2026-07-10).
_FRAMEWORKS_0_6_0 = {
    "faster-whisper": "1.2.1",
    "CTranslate2": "4.7.1",
    "ONNX Runtime": "1.26.0",
    "ORT GenAI": "0.14.1",
    "PySide6": "6.11.0",
    "NumPy": "2.4.3",
    "Nemotron providers": "CPU only",
    "stt_app": "0.6.0",
    "stt_app source": "335bb8e76c98",
    "Transformers.js": "4.1.0",
    "Tokenizers.js": "0.1.3",
    "ONNX Runtime Node": "1.24.3",
    "ONNX Runtime Web": "1.26.0-dev.20260410-5e55544225",
    "CUDA": "not detected",
}


def test_frameworks_are_split_by_kind():
    assert framework_groups(_FRAMEWORKS_0_6_0) == [
        ("App", "stt_app 0.6.0, source revision 335bb8e76c98"),
        (
            "Python runtimes",
            (
                "faster-whisper 1.2.1, CTranslate2 4.7.1, ONNX Runtime 1.26.0, "
                "ORT GenAI 0.14.1, PySide6 6.11.0, NumPy 2.4.3, "
                "Nemotron providers CPU only"
            ),
        ),
        (
            "Node.js runtimes",
            (
                "Transformers.js 4.1.0, Tokenizers.js 0.1.3, "
                "ONNX Runtime Node 1.24.3, "
                "ONNX Runtime Web 1.26.0-dev.20260410-5e55544225"
            ),
        ),
        ("CUDA", "not detected"),
    ]
    assert framework_groups({"CUDA driver API": "12.4", "CUDA Toolkit": "12.1"}) == [
        ("CUDA", "driver API 12.4, Toolkit 12.1")
    ]
    assert framework_groups({}) == []


def _stored(environment: dict | None) -> BenchmarkHistoryEntry:
    raw = BenchmarkHistoryEntry.new(
        status="completed",
        summary="Benchmark summary:\nlarge-v3-turbo",
        options=_options(["large-v3-turbo"]),
        cases=[_case("large-v3-turbo", "cpu")],
    ).to_dict()
    if environment is None:
        del raw["environment"]
    else:
        raw["environment"] = environment
    return BenchmarkHistoryEntry.from_dict(raw)


def test_runs_of_every_stored_format_open_with_their_frameworks_by_kind(tmp_path):
    """The earliest runs stored no environment, the next ones five framework
    versions, those of 0.6.0 fourteen; each opens, and no Frameworks row is a
    single line to be read in a tooltip."""
    dialog, app = _dialog(tmp_path, ["large-v3-turbo"])
    for environment, expected in (
        (None, set()),
        ({"os": "Windows"}, set()),
        (
            {"frameworks": {"faster-whisper": "1.2.0", "Transformers.js": "4.0.0"}},
            {"Python runtimes", "Node.js runtimes"},
        ),
        (
            {"frameworks": _FRAMEWORKS_0_6_0, "node": "v24.10.0"},
            {"App", "Python runtimes", "Node.js runtimes", "CUDA"},
        ),
    ):
        dialog.benchmark_results_panel.show_entry(_stored(environment))
        overview = _overview(dialog)
        assert "Frameworks" not in overview
        kinds = {"App", "Python runtimes", "Node.js runtimes", "CUDA"}
        assert kinds & set(overview) == expected, environment
    _ = app


def test_a_long_details_value_wraps_and_rewraps_with_the_window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    view.set_entry(_stored({"frameworks": _FRAMEWORKS_0_6_0}))
    table = view.overview_table
    view.resize(420, 700)
    view.show()
    QtTest.QTest.qWait(50)
    app.processEvents()
    row = next(
        r
        for r in range(table.rowCount())
        if table.item(r, 0).text() == "Python runtimes"
    )
    single = table.rowHeight(0)
    narrow = table.rowHeight(row)

    view.resize(2400, 700)
    QtTest.QTest.qWait(50)
    app.processEvents()
    wide = table.rowHeight(row)
    view.hide()

    # At least one text line taller than a one-line row. Not "twice a one-line
    # row": a row's padding is not a line, and after other tests in the same
    # session it measured 33 px for one line and 51 for two.
    line = table.fontMetrics().lineSpacing()
    assert narrow - single >= line - 2, (narrow, single, line)
    assert wide < narrow
    item = table.item(row, 1)
    assert item.toolTip() == ""
    assert table.textElideMode() == QtCore.Qt.ElideNone


# The owner's 2026-08-26 run had a path of this shape: Qt wraps only where a
# line may break, and a path has no space, so at 13.5 pt it read "C:" and a
# clipped rest. The letters have no break opportunity of any kind.
_LONG_PATH = (
    "C:\\Users\\someone\\AppData\\Roaming\\stt_app\\recordings\\"
    "recording_20260826_001258_770300.wav"
)
_LETTERS = "abcdefghij" * 16


def _long_values_entry() -> BenchmarkHistoryEntry:
    entry = _stored({"frameworks": _FRAMEWORKS_0_6_0})
    entry.options.audio_path = _LONG_PATH
    entry.options.model_names = [_LETTERS]
    return entry


def _value_cell_fit(table: QtWidgets.QTableWidget, row: int) -> tuple[list, float, int]:
    """The widths of the lines the Value cell draws, the width they have,
    and the height the drawn lines need.

    Laid out as the style draws an item: the delegate's text, word wrap, the
    style's text rectangle less its margin on both sides.
    """
    index = table.model().index(row, 1)
    delegate = table.itemDelegateForColumn(1) or table.itemDelegate()
    option = QtWidgets.QStyleOptionViewItem()
    option.initFrom(table.viewport())
    option.rect = table.visualRect(index)
    option.font = table.font()
    delegate.initStyleOption(option, index)
    option.features |= QtWidgets.QStyleOptionViewItem.WrapText
    style = table.style()
    text_rect = style.subElementRect(
        QtWidgets.QStyle.SE_ItemViewItemText, option, table
    )
    margin = style.pixelMetric(QtWidgets.QStyle.PM_FocusFrameHMargin, None, table) + 1
    available = text_rect.width() - 2 * margin
    layout = QtGui.QTextLayout(option.text, option.font)
    text_option = QtGui.QTextOption()
    text_option.setWrapMode(QtGui.QTextOption.WordWrap)
    layout.setTextOption(text_option)
    layout.beginLayout()
    widths: list[float] = []
    height = 0.0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(available)
        widths.append(line.naturalTextWidth())
        height += line.height()
    layout.endLayout()
    return widths, available, math.ceil(height)


def _assert_every_value_line_fits(table: QtWidgets.QTableWidget, label: str) -> None:
    for row in range(table.rowCount()):
        widths, available, height = _value_cell_fit(table, row)
        name = table.item(row, 0).text()
        assert max(widths) <= available + 0.5, (label, name, widths, available)
        assert table.rowHeight(row) >= height, (label, name, table.rowHeight(row))


def test_a_value_without_spaces_wraps_inside_its_cell_in_a_narrow_view():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    view.set_entry(_long_values_entry())
    view.resize(380, 520)
    view.show()
    QtTest.QTest.qWait(50)
    app.processEvents()

    _assert_every_value_line_fits(view.overview_table, "380 px view")
    view.hide()


def test_a_value_without_spaces_wraps_inside_its_cell_at_the_settings_minimum(
    tmp_path,
):
    with _AppFont(13.5) as app:
        dialog, _ = _dialog(tmp_path, ["large-v3-turbo"])
        dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
        dialog.show()
        QtTest.QTest.qWait(50)
        app.processEvents()
        dialog.resize(dialog.minimumWidth(), dialog.height())
        dialog.benchmark_results_panel.show_entry(_long_values_entry())
        QtTest.QTest.qWait(50)
        app.processEvents()

        _assert_every_value_line_fits(
            dialog.benchmark_summary_text.overview_table,
            f"13.5 pt at {dialog.width()} px",
        )
        dialog.hide()


def test_break_opportunities_only_change_how_a_value_is_drawn():
    zwsp = "\u200b"
    assert _breakable_display_text("C:\\a_b.wav") == (
        f"C:{zwsp}\\{zwsp}a_{zwsp}b.{zwsp}wav"
    )
    # A stretch of more than 24 characters with no break gets one every 12.
    assert _breakable_display_text("x" * 30) == (
        f"{'x' * 12}{zwsp}{'x' * 12}{zwsp}{'x' * 6}"
    )
    assert _breakable_display_text("x" * 24) == "x" * 24
    assert _breakable_display_text("two words") == "two words"
    for text in (_LONG_PATH, _LETTERS, "2026-10-03 22:27", ""):
        assert _breakable_display_text(text).replace(zwsp, "") == text


def test_ctrl_c_copies_a_long_value_exactly_as_stored(copied_texts):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    view.set_entry(_long_values_entry())
    table = view.overview_table
    audio = next(
        r for r in range(table.rowCount()) if table.item(r, 0).text() == "Audio"
    )
    copy = next(
        action
        for action in table.actions()
        if action.shortcut() == QtGui.QKeySequence(QtGui.QKeySequence.Copy)
    )

    table.setCurrentCell(audio, 1)
    copy.trigger()

    assert copied_texts == [_LONG_PATH]
    assert "\u200b" not in copied_texts[0]


def test_details_values_can_be_selected_and_copied(copied_texts):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    view.set_entry(_stored({"frameworks": _FRAMEWORKS_0_6_0}))
    table = view.overview_table
    row = next(r for r in range(table.rowCount()) if table.item(r, 0).text() == "CUDA")

    table.setCurrentCell(row, 1)
    view.copy_selected_overview()
    table.clearSelection()
    table.item(row, 0).setSelected(True)
    table.item(row, 1).setSelected(True)
    view.copy_selected_overview()

    assert copied_texts == ["not detected", "CUDA\tnot detected"]
    shortcuts = [action.shortcut() for action in table.actions()]
    assert QtGui.QKeySequence(QtGui.QKeySequence.Copy) in shortcuts


def test_the_live_overview_points_at_the_transcripts_tab(tmp_path):
    """It said the transcripts were "available below"; below is the
    results table, and they are on the Transcripts tab."""
    dialog, app = _dialog(tmp_path, ["large-v3-turbo"])

    dialog.benchmark_results_panel.show_live(
        "summary", [_case("large-v3-turbo", "cpu")]
    )

    hint = _overview(dialog)["Transcripts"]
    assert "Transcripts tab" in hint
    assert "below" not in hint
    _ = app
