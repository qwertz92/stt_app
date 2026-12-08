"""Where a benchmark shows the device a case really ran on, the CPU clock and
the power settings: the Cases table, the results table, Details and exports."""

from __future__ import annotations

import csv
import io

from PySide6 import QtCore, QtWidgets
from test_benchmark_results_ux import _dialog, _failed_case, _measured_case
from test_benchmark_transcript_ui import _entry, _run

from stt_app import benchmark_history
from stt_app.benchmark_environment import BenchmarkEnvironment, CpuClockReading
from stt_app.local_benchmark import (
    BENCHMARK_APPENDED_EXPORT_HEADERS,
    PlannedBenchmarkCase,
    format_benchmark_summary,
)
from stt_app.settings_dialog_benchmark import (
    _BENCHMARK_RESULT_DEVICE_COLUMN,
    _BENCHMARK_RESULT_STATUS_COLUMN,
    _benchmark_plan_done_status,
    _BenchmarkDetailsView,
)

_COMPUTE_COLUMN = _BENCHMARK_RESULT_DEVICE_COLUMN + 1
_CLOCK = CpuClockReading(5237.0, 4701.0, 60.0)
_CLOCK_TEXT = "5.24 GHz average over all cores (nominal 4.70 GHz)"
_POWER = BenchmarkEnvironment(
    cpu_clock="4.70 GHz nominal",
    power_source="AC power (no battery)",
    power_plan="Balanced",
    power_mode="Balanced",
    processor_boost_mode="Aggressive",
    maximum_processor_state="100 %",
)


def _case(model="large-v3-turbo", *, requested, device, requested_compute, compute):
    case = _measured_case(model, 0.1, device=device)
    case.requested_device = requested
    case.compute_type = compute
    case.requested_compute_type = requested_compute
    case.cpu_clock = _CLOCK
    return case


def _auto_int8():
    """faster-whisper asked for auto/int8: CTranslate2 ran cpu/int8_float32."""
    return _case(
        requested="auto", device="cpu", requested_compute="int8", compute="int8_float32"
    )


def _refused():
    """An explicit device and compute type the runtime did not honour."""
    return _case(
        requested="webgpu",
        device="cpu",
        requested_compute="float16",
        compute="float32",
    )


def test_each_cell_shows_one_value_what_really_ran():
    dialog, _app = _dialog()
    table = dialog.benchmark_results_table
    # Stored before this change: no request recorded, shown as stored.
    old = _measured_case("large-v3", 0.2, device="auto")

    dialog.benchmark_results_panel.show_cases([_auto_int8(), _refused(), old])

    devices = [
        table.item(row, _BENCHMARK_RESULT_DEVICE_COLUMN).text() for row in range(3)
    ]
    computes = [table.item(row, _COMPUTE_COLUMN).text() for row in range(3)]
    # int8_float32 is int8 under CTranslate2's exact name: the request's name.
    assert devices == ["cpu", "cpu", "auto"]
    assert computes == ["int8", "float32", "int8"]
    assert not any("->" in text for text in devices + computes)


def test_only_an_explicit_request_that_was_not_honoured_is_said_in_words():
    dialog, _app = _dialog()
    table = dialog.benchmark_results_table
    dialog.benchmark_results_panel.show_cases([_auto_int8(), _refused()])

    statuses = [table.item(row, _BENCHMARK_RESULT_STATUS_COLUMN) for row in range(2)]
    assert [item.text() for item in statuses] == ["OK", "OK"]
    assert statuses[0].toolTip() == ""
    assert statuses[1].toolTip() == (
        "Asked for webgpu, ran on cpu; asked for float16, ran as float32"
    )
    assert _benchmark_plan_done_status(_auto_int8()) == "Done (RTF 0.100)"
    assert _benchmark_plan_done_status(_refused()) == (
        "Done (RTF 0.100), asked for webgpu, ran on cpu; "
        "asked for float16, ran as float32"
    )


def test_the_transcripts_line_says_when_a_request_was_not_honoured():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    entry = _entry([_run(1, "hello")])
    entry.cases = [_auto_int8(), _refused()]
    view = _BenchmarkDetailsView()

    view.set_entry(entry)

    table = view.transcripts_table
    assert [table.item(row, 1).text() for row in range(2)] == [
        "cpu",
        "cpu (asked for webgpu, ran on cpu; asked for float16, ran as float32)",
    ]
    assert (
        table.item(1, 0)
        .data(QtCore.Qt.UserRole + 1)
        .startswith("large-v3-turbo · cpu (asked for webgpu")
    )


def test_the_cases_table_names_the_device_auto_will_resolve_to():
    dialog, _app = _dialog()
    dialog._set_benchmark_plan_rows(
        [
            PlannedBenchmarkCase(
                "large-v3-turbo", "auto", "int8", expected_device="cpu"
            ),
            PlannedBenchmarkCase(
                "cohere-transcribe-03-2026", "auto", "onnx-q4", expected_device="auto"
            ),
            PlannedBenchmarkCase("cohere-transcribe-03-2026", "webgpu", "onnx-q4"),
        ]
    )
    table = dialog.benchmark_plan_table

    assert [table.item(row, 2).text() for row in range(3)] == ["cpu", "auto", "webgpu"]


def test_details_show_the_cpu_clock_during_the_run_and_the_power_settings():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    entry = _entry([_run(1, "hello")])
    entry.cases = [_auto_int8()]
    entry.environment = _POWER
    view = _BenchmarkDetailsView()

    view.set_entry(entry)

    rows = {
        view.overview_table.item(row, 0).text(): view.overview_table.item(row, 1).text()
        for row in range(view.overview_table.rowCount())
    }
    assert rows["CPU clock during the run"] == _CLOCK_TEXT
    assert rows["Power source"] == "AC power (no battery)"
    assert rows["Power mode"] == "Balanced"
    assert rows["Processor boost mode (power plan)"] == "Aggressive"
    assert rows["Maximum processor state (power plan)"] == "100 %"

    # A run stored before: none of the rows, nothing empty in their place.
    old = _entry([_run(1, "hello")])
    view.set_entry(old)
    names = [
        view.overview_table.item(row, 0).text()
        for row in range(view.overview_table.rowCount())
    ]
    assert "CPU clock during the run" not in names
    assert "Power source" not in names


def test_the_run_clock_leaves_out_failed_cases():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    failed = _failed_case("large-v3")
    # A failure stored with a clock (as a build of 2026-12-07 did): left out.
    failed.cpu_clock = CpuClockReading(5400.0, 4701.0, 0.4)
    entry = _entry([_run(1, "hello")])
    entry.cases = [_auto_int8(), failed]
    view = _BenchmarkDetailsView()

    view.set_entry(entry)

    rows = {
        view.overview_table.item(row, 0).text(): view.overview_table.item(row, 1).text()
        for row in range(view.overview_table.rowCount())
    }
    assert rows["CPU clock during the run"] == _CLOCK_TEXT


def test_the_text_summary_carries_the_device_the_note_and_the_run_clock():
    summary = format_benchmark_summary(
        [_auto_int8(), _refused()],
        environment=BenchmarkEnvironment(power_plan="Balanced"),
    )

    assert "- large-v3-turbo (cpu/int8):" in summary
    assert (
        "[ok; asked for webgpu, ran on cpu; asked for float16, ran as float32]"
    ) in summary
    assert f"- CPU clock during the run: {_CLOCK_TEXT}" in summary
    assert "- Power plan: Balanced" in summary


def test_exports_keep_device_as_the_request_and_append_what_is_new():
    entry = _entry([_run(1, "hello")])
    entry.cases = [_refused()]
    entry.environment = _POWER

    text = benchmark_history._csv_bytes(entry).decode("utf-8")
    header = next(csv.reader(io.StringIO(text)))
    rows = list(csv.DictReader(io.StringIO(text)))

    assert header[-len(BENCHMARK_APPENDED_EXPORT_HEADERS) :] == list(
        BENCHMARK_APPENDED_EXPORT_HEADERS
    )
    assert rows[0]["device"] == "webgpu"
    assert rows[0]["compute_type"] == "float16"
    assert rows[0]["device_used"] == "cpu"
    assert rows[0]["compute_type_used"] == "float32"
    assert float(rows[0]["cpu_clock_average_mhz"]) == 5237.0
    assert float(rows[0]["cpu_nominal_mhz"]) == 4701.0
    assert rows[0]["environment_power_plan"] == "Balanced"
    assert rows[0]["environment_processor_boost_mode"] == "Aggressive"
    context = dict(benchmark_history._context_rows(entry))
    assert context["CPU clock during the run"] == _CLOCK_TEXT


def test_an_old_case_exports_what_it_stored_and_empty_new_cells():
    entry = _entry([_run(1, "hello")])

    rows = list(
        csv.DictReader(io.StringIO(benchmark_history._csv_bytes(entry).decode("utf-8")))
    )

    assert rows[0]["device"] == "cpu"
    assert rows[0]["device_used"] == ""
    assert rows[0]["cpu_clock_average_mhz"] == ""
    assert rows[0]["cpu_nominal_mhz"] == ""


def test_the_cli_csv_has_the_same_columns_in_the_same_places(tmp_path):
    from stt_app.local_benchmark import _write_csv

    entry = _entry([_run(1, "hello")])
    entry.cases = [_refused()]
    entry.environment = _POWER
    history_header = next(
        csv.reader(io.StringIO(benchmark_history._csv_bytes(entry).decode("utf-8")))
    )
    path = tmp_path / "out.csv"
    _write_csv(path, [_refused()], environment=_POWER)

    text = path.read_text(encoding="utf-8")
    header = next(csv.reader(io.StringIO(text)))
    rows = list(csv.DictReader(io.StringIO(text)))
    assert header[-len(BENCHMARK_APPENDED_EXPORT_HEADERS) :] == list(
        BENCHMARK_APPENDED_EXPORT_HEADERS
    )
    assert header.index("row_type") < header.index("device") < header.index("error")
    assert history_header.index("error") < history_header.index("device_used")
    assert rows[0]["device"] == "webgpu"
    assert rows[0]["device_used"] == "cpu"
    assert float(rows[0]["cpu_clock_average_mhz"]) == 5237.0
    assert rows[0]["environment_power_plan"] == "Balanced"
