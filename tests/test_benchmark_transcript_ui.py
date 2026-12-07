from __future__ import annotations

import threading

from PySide6 import QtCore, QtTest, QtWidgets
from test_settings_dialog_connection import (
    _FakeLogger,
    _FakeSecretStore,
    _FakeSettingsStore,
)

from stt_app.benchmark_history import (
    BenchmarkHistoryEntry,
    BenchmarkHistoryStore,
    BenchmarkOptions,
)
from stt_app.local_benchmark import BenchmarkCase, BenchmarkRun
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_dialog_benchmark import (
    _BenchmarkDetailsView,
    _BenchmarkHistoryTable,
)
from stt_app.settings_store import AppSettings


def _run(index: int, transcript: str) -> BenchmarkRun:
    return BenchmarkRun(
        run_index=index,
        seconds=1.0,
        audio_duration_seconds=2.0,
        real_time_factor=0.5,
        transcript_chars=len(transcript),
        transcript_words=len(transcript.split()),
        detected_language="en",
        language_probability=0.9,
        transcript=transcript,
    )


def _entry(runs: list[BenchmarkRun]) -> BenchmarkHistoryEntry:
    return BenchmarkHistoryEntry.new(
        status="completed",
        summary="Benchmark summary:\nraw legacy text",
        options=BenchmarkOptions(
            audio_path="C:/sample.wav",
            audio_name="sample.wav",
            model_names=["small"],
            device="auto",
            compute_type="int8",
            webgpu_devices=["auto"],
            runs=len(runs),
            beam_size=5,
            language="auto",
            vad_filter=False,
            warmup=True,
            threads=0,
        ),
        cases=[
            BenchmarkCase(
                model="small",
                device="cpu",
                compute_type="int8",
                download_seconds=0.0,
                load_seconds=0.2,
                runs=runs,
            )
        ],
    )


def test_benchmark_details_renders_all_runs_and_marks_variation():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()

    view.set_entry(
        _entry(
            [
                _run(1, "hello world"),
                _run(2, "hello world"),
                _run(3, "hello worlds"),
            ]
        )
    )

    assert view.toPlainText().startswith("Benchmark summary:")
    assert view.transcripts_table.rowCount() == 3
    assert view.transcripts_table.item(0, 3).text() == "Reference"
    assert view.transcripts_table.item(1, 3).text() == "Identical to run 1"
    assert view.transcripts_table.item(2, 3).text() == "Differs from run 1"
    view.transcripts_table.selectRow(2)
    assert "hello worlds" in view.transcript_text.toPlainText()


def test_benchmark_details_shows_when_a_fresh_run_produces_no_text():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    empty = _entry([_run(1, "")])

    view.set_live_results("Run in progress", empty.cases)

    assert view.transcripts_table.item(0, 3).text() == "No text"
    assert "No transcript text is available for this run." in (
        view.transcript_text.toPlainText()
    )


def test_benchmark_details_shows_a_legacy_run_without_a_stored_transcript():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    raw = _entry([_run(1, "some text")]).to_dict()
    del raw["cases"][0]["runs"][0]["transcript"]

    view.set_entry(BenchmarkHistoryEntry.from_dict(raw))

    assert view.transcripts_table.item(0, 3).text() == "No text"
    assert view.transcripts_table.item(0, 4).text() == "2"


def test_benchmark_history_table_keeps_existing_list_compatibility():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    table = _BenchmarkHistoryTable(1, 2)
    table.setItem(0, 0, QtWidgets.QTableWidgetItem("entry"))

    table.setCurrentRow(0)

    assert table.count() == 1
    assert table.item(0).text() == "entry"
    assert table.currentRow() == 0


def test_a_history_row_activated_during_a_run_opens_a_window_and_leaves_the_run(
    tmp_path,
):
    """A double-click or Enter opens the row's run in a window of its own,
    also during a run, and must not touch the running benchmark's state.

    It used to load the row into Results, which replaced
    `_current_benchmark_cases` -- the very list the next finished case appends
    to -- so the stored run's cases and the running one's were mixed in one
    table, and it was refused during a run for that reason.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    stored = _entry([_run(1, "stored transcript")])
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    dialog._benchmark_history_store.add_entry(stored)
    dialog._refresh_benchmark_history_list()
    assert dialog.benchmark_history_list.rowCount() == 1

    live_case = _entry([_run(1, "live transcript")]).cases[0]
    live_options = _entry([_run(1, "live")]).options
    dialog._current_benchmark_cases = [live_case]
    dialog._current_benchmark_options = live_options
    dialog._current_benchmark_environment = None
    dialog._active_benchmark_thread = threading.Thread(target=lambda: None)

    table = dialog.benchmark_history_list
    item = table.item(0, 2)
    assert item is not None
    table.itemActivated.emit(item)
    app.processEvents()

    assert dialog._current_benchmark_cases == [live_case]
    assert dialog._current_benchmark_options is live_options
    assert dialog._current_benchmark_environment is None
    window = dialog._benchmark_result_windows[stored.identity_key()]
    assert window.entry.identity_key() == stored.identity_key()
    dialog._close_all_benchmark_results_windows()
    dialog._active_benchmark_thread = None


def test_enter_on_a_history_row_opens_its_window_and_nothing_else(tmp_path):
    """Qt's view emits `activated` on Enter and then passes the key on, and
    a dialog presses its default button on Enter."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    stored = _entry([_run(1, "stored transcript")])
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    dialog._benchmark_history_store.add_entry(stored)
    dialog._refresh_benchmark_history_list()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.show()
    app.processEvents()
    table = dialog.benchmark_history_list
    table.setCurrentRow(0)
    table.setFocus()
    seen: list[QtCore.QEvent.Type] = []

    class _DialogKeys(QtCore.QObject):
        def eventFilter(self, _watched, event):
            if event.type() == QtCore.QEvent.KeyPress:
                seen.append(event.type())
            return False

    spy = _DialogKeys()
    dialog.installEventFilter(spy)
    QtTest.QTest.keyClick(table, QtCore.Qt.Key_Return)
    app.processEvents()
    dialog.removeEventFilter(spy)

    assert list(dialog._benchmark_result_windows) == [stored.identity_key()]
    assert seen == [], "the Enter key reached the dialog"
    assert dialog.isVisible() is True
    dialog._close_all_benchmark_results_windows()
    dialog.hide()


def _case(model: str, transcripts: list[str]) -> BenchmarkCase:
    return BenchmarkCase(
        model=model,
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.2,
        runs=[_run(index + 1, text) for index, text in enumerate(transcripts)],
    )


def test_a_finished_case_leaves_the_transcript_the_reader_opened():
    """`set_live_results` runs once per finished case, for the whole run.

    Rebuilding the table used to end in `selectRow(0)`, so anyone reading run 3
    of the first model was thrown back to run 1 the moment the next model
    finished -- repeatedly, and with no way to keep a transcript on screen
    while a multi-model benchmark was still going.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    first = _case("large-v3-turbo", ["one", "two", "three"])
    view.set_live_results("running", [first])
    app.processEvents()

    view.transcripts_table.selectRow(2)
    app.processEvents()
    opened = view.transcript_text.toPlainText()
    assert "run 3" in opened

    view.set_live_results("running", [_case("small", ["alpha"]), first])
    app.processEvents()

    assert view.transcripts_table.rowCount() == 4
    assert view.transcript_text.toPlainText() == opened
    row = view.transcripts_table.currentRow()
    item = view.transcripts_table.item(row, 0)
    assert item is not None
    assert item.data(QtCore.Qt.UserRole + 1).endswith("run 3")


def test_the_first_transcript_is_opened_when_the_selected_one_is_gone():
    """Falling back to row 0 is still right when the row cannot be restored.

    Loading a different history entry replaces every row, and an empty pane
    with a populated table would be worse than starting at the top.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    view.set_live_results("running", [_case("large-v3-turbo", ["one", "two"])])
    app.processEvents()
    view.transcripts_table.selectRow(1)
    app.processEvents()

    view.set_live_results("running", [_case("large-v3", ["different"])])
    app.processEvents()

    assert view.transcripts_table.currentRow() == 0
    assert "different" in view.transcript_text.toPlainText()


def test_two_cases_that_fell_back_to_the_same_device_are_told_apart():
    """`case.device` is the device the runtime *resolved*, not the one asked for.

    Benchmarking one ONNX model against "All explicit targets" on a machine
    with no usable GPU brings both the webgpu and the dml case back as `cpu`,
    so their rows are identical in every visible column. Matching only on the
    visible label would restore the reader onto the first of the two whichever
    one they had opened.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = _BenchmarkDetailsView()
    webgpu_attempt = _case("granite-speech-5.0-2b", ["from the webgpu attempt"])
    dml_attempt = _case("granite-speech-5.0-2b", ["from the dml attempt"])
    view.set_live_results("running", [webgpu_attempt, dml_attempt])
    app.processEvents()

    assert view.transcripts_table.rowCount() == 2
    first = view.transcripts_table.item(0, 0)
    second = view.transcripts_table.item(1, 0)
    assert first is not None and second is not None
    # The visible identity really is ambiguous; the selection key is not.
    assert first.data(QtCore.Qt.UserRole + 1) == second.data(QtCore.Qt.UserRole + 1)
    assert first.data(QtCore.Qt.UserRole + 2) != second.data(QtCore.Qt.UserRole + 2)

    view.transcripts_table.selectRow(1)
    app.processEvents()
    assert "from the dml attempt" in view.transcript_text.toPlainText()

    # A third case finishes; the reader stays on the second, not the first.
    view.set_live_results(
        "running", [webgpu_attempt, dml_attempt, _case("large-v3-turbo", ["later"])]
    )
    app.processEvents()

    assert view.transcripts_table.currentRow() == 1
    assert "from the dml attempt" in view.transcript_text.toPlainText()
