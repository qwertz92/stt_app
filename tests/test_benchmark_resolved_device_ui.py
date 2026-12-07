"""Where a benchmark shows the device a case really ran on, the CPU clock and
the power settings: the Cases table, the results table, Details and exports."""

from __future__ import annotations

import csv
import io

from PySide6 import QtWidgets
from test_benchmark_results_ux import _dialog, _measured_case
from test_benchmark_transcript_ui import _entry, _run

from stt_app import benchmark_history
from stt_app.benchmark_environment import BenchmarkEnvironment, CpuClockReading
from stt_app.local_benchmark import PlannedBenchmarkCase, format_benchmark_summary
from stt_app.settings_dialog_benchmark import (
    _BENCHMARK_RESULT_DEVICE_COLUMN,
    _BenchmarkDetailsView,
)

_COMPUTE_COLUMN = _BENCHMARK_RESULT_DEVICE_COLUMN + 1
_CLOCK = CpuClockReading(5237.0, 5288.0, 4701.0, 60.0)
_CLOCK_TEXT = "5.24 GHz average, 5.29 GHz peak (nominal 4.70 GHz)"


def _resolved_case():
    case = _measured_case("small", 0.1, device="cpu")
    case.requested_device = "auto"
    case.compute_type = "float32"
    case.requested_compute_type = "float16"
    case.cpu_clock = _CLOCK
    return case


def test_the_results_show_the_request_only_where_the_runtime_resolved_it():
    dialog, _app = _dialog()
    table = dialog.benchmark_results_table
    same = _measured_case("cohere-transcribe-03-2026", 0.05, device="webgpu")
    same.requested_device = "webgpu"
    same.requested_compute_type = "int8"
    # Stored before this change: no request recorded, shown as stored.
    old = _measured_case("tiny", 0.2, device="auto")

    dialog.benchmark_results_panel.show_cases([_resolved_case(), same, old])

    devices = [
        table.item(row, _BENCHMARK_RESULT_DEVICE_COLUMN).text() for row in range(3)
    ]
    computes = [table.item(row, _COMPUTE_COLUMN).text() for row in range(3)]
    assert devices == ["auto -> cpu", "webgpu", "auto"]
    assert computes == ["float16 -> float32", "int8", "int8"]


def test_the_cases_table_names_the_device_auto_will_resolve_to():
    dialog, _app = _dialog()
    dialog._set_benchmark_plan_rows(
        [
            PlannedBenchmarkCase("small", "auto", "int8", expected_device="cpu"),
            PlannedBenchmarkCase(
                "cohere-transcribe-03-2026", "auto", "onnx-q4", expected_device="auto"
            ),
        ]
    )
    table = dialog.benchmark_plan_table

    assert [table.item(row, 2).text() for row in range(2)] == ["auto -> cpu", "auto"]


def test_details_show_the_cpu_clock_during_the_run_and_the_power_settings():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    entry = _entry([_run(1, "hello")])
    entry.cases = [_resolved_case()]
    entry.environment = BenchmarkEnvironment(
        cpu_clock="4.70 GHz nominal",
        power_source="AC power (no battery)",
        power_plan="Balanced",
        power_mode="Balanced",
        processor_boost_mode="Aggressive",
        maximum_processor_state="100 %",
    )
    view = _BenchmarkDetailsView()

    view.set_entry(entry)

    rows = {
        view.overview_table.item(row, 0).text(): view.overview_table.item(row, 1).text()
        for row in range(view.overview_table.rowCount())
    }
    assert rows["CPU clock during the run"] == _CLOCK_TEXT
    assert rows["Power source"] == "AC power (no battery)"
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


def test_the_text_summary_carries_the_resolved_device_and_the_run_clock():
    summary = format_benchmark_summary(
        [_resolved_case()],
        environment=BenchmarkEnvironment(power_plan="Balanced"),
    )

    assert "- small (auto -> cpu/float16 -> float32):" in summary
    assert f"- CPU clock during the run: {_CLOCK_TEXT}" in summary
    assert "- Power plan: Balanced" in summary


def test_exports_carry_the_request_the_clock_and_the_power_settings():
    entry = _entry([_run(1, "hello")])
    entry.cases = [_resolved_case()]
    entry.environment = BenchmarkEnvironment(
        power_source="AC power (no battery)",
        power_plan="Balanced",
        power_mode="Balanced",
        processor_boost_mode="Aggressive",
        maximum_processor_state="100 %",
    )

    rows = list(
        csv.DictReader(io.StringIO(benchmark_history._csv_bytes(entry).decode("utf-8")))
    )

    assert rows[0]["device"] == "cpu"
    assert rows[0]["requested_device"] == "auto"
    assert rows[0]["requested_compute_type"] == "float16"
    assert float(rows[0]["cpu_clock_average_mhz"]) == 5237.0
    assert float(rows[0]["cpu_clock_peak_mhz"]) == 5288.0
    assert float(rows[0]["cpu_nominal_mhz"]) == 4701.0
    assert rows[0]["environment_power_plan"] == "Balanced"
    assert rows[0]["environment_processor_boost_mode"] == "Aggressive"
    context = dict(benchmark_history._context_rows(entry))
    assert context["CPU clock during the run"] == _CLOCK_TEXT


def test_an_unmeasured_clock_exports_empty_cells_not_zero():
    entry = _entry([_run(1, "hello")])

    rows = list(
        csv.DictReader(io.StringIO(benchmark_history._csv_bytes(entry).decode("utf-8")))
    )

    assert rows[0]["cpu_clock_average_mhz"] == ""
    assert rows[0]["cpu_nominal_mhz"] == ""
    assert rows[0]["requested_device"] == ""


def test_the_cli_csv_has_the_same_new_columns(tmp_path):
    from stt_app.local_benchmark import _write_csv

    path = tmp_path / "out.csv"
    _write_csv(
        path,
        [_resolved_case()],
        environment=BenchmarkEnvironment(power_plan="Balanced"),
    )

    rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))
    assert rows[0]["requested_device"] == "auto"
    assert float(rows[0]["cpu_clock_average_mhz"]) == 5237.0
    assert rows[0]["environment_power_plan"] == "Balanced"
