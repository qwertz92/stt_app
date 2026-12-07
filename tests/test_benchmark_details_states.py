"""What the Results "Details" overview says in each state of a run."""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from test_benchmark_run_progress import _armed_dialog, _case, _dialog, _options

from stt_app.benchmark_environment import BenchmarkEnvironment, framework_groups
from stt_app.benchmark_history import BenchmarkHistoryEntry
from stt_app.local_benchmark import BenchmarkCancelled
from stt_app.settings_dialog_benchmark import (
    _benchmark_created_label,
    _BenchmarkDetailsView,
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
    dialog, app = _dialog(tmp_path, ["small"])
    entry = BenchmarkHistoryEntry.new(
        status="completed",
        summary="Benchmark summary:\nsmall",
        options=_options(["small"]),
        cases=[_case("small", "cpu")],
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
        return [_case("small", "cpu")]

    monkeypatch.setattr("stt_app.settings_dialog.run_benchmark_cases", _fake_run)
    dialog, app = _armed_dialog(monkeypatch, tmp_path, ["small"])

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
    dialog, app = _armed_dialog(monkeypatch, tmp_path, ["small"])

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
        summary="Benchmark summary:\nsmall",
        options=_options(["small"]),
        cases=[_case("small", "cpu")],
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
    dialog, app = _dialog(tmp_path, ["small"])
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
    dialog, app = _dialog(tmp_path, ["small"])

    dialog.benchmark_results_panel.show_live("summary", [_case("small", "cpu")])

    hint = _overview(dialog)["Transcripts"]
    assert "Transcripts tab" in hint
    assert "below" not in hint
    _ = app
