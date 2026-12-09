"""The Run Benchmark window keeps its Run/Cancel row still and in view.

Measured before the row left the scroll area (860x880 window, 9 pt): opening
"Show Run Options" pushed Run Benchmark from y=778 to y=1073, below the
812 px viewport; an inventory scan landing with a 13th model moved it by
20 px; a long audio path wrapping its status line moved it by 9 px; and with
twelve models the button's lower 19 px sat below the viewport at the
default size, so the window's one primary action needed a scroll to reach.
"""

from __future__ import annotations

import pytest
from PySide6 import QtCore, QtWidgets
from test_benchmark_run_progress import _armed_dialog, _case, _dialog
from test_settings_dialog_general_ux import _AppFont

from stt_app.config import VALID_MODEL_SIZES

_MANY_MODELS = [
    "large-v3-turbo",
    "fluid-speech-pro",
    "small",
    "large-v3",
    "large-v3",
    "large-v3-turbo",
    "granite-speech-5.0-2b",
    "parakeet-tdt-0.6b-v3",
    "cohere-transcribe-03-2026",
    "granite-5.0-470m-turboctc-multi",
    "nemotron-3.5-asr-0.6b",
]


def _settle(app: QtWidgets.QApplication) -> None:
    for _ in range(10):
        app.processEvents()


def _shown_window(tmp_path, models):
    dialog, app = _dialog(tmp_path, models)
    window = dialog.benchmark_window
    window.resize(860, 880)
    window.show()
    _settle(app)
    return dialog, app, window


def _rect_in(window: QtWidgets.QWidget, widget: QtWidgets.QWidget) -> QtCore.QRect:
    return QtCore.QRect(widget.mapTo(window, QtCore.QPoint(0, 0)), widget.size())


def test_run_and_cancel_stay_put_and_visible_whatever_the_window_shows(tmp_path):
    dialog, app, window = _shown_window(tmp_path, ["large-v3", "large-v3-turbo"])
    buttons = (dialog.run_benchmark_button, dialog.cancel_benchmark_button)

    def geometry():
        _settle(app)
        return [_rect_in(window, button) for button in buttons]

    before = geometry()
    for rect in before:
        assert window.rect().contains(rect), f"{rect} lies outside the window"
    # Outside the scrolling content: no scroll position can hide them.
    for button in buttons:
        assert not dialog.benchmark_setup_scroll.isAncestorOf(button)

    dialog.benchmark_options_toggle.click()
    assert geometry() == before, "opening the run options moved Run/Cancel"
    dialog.benchmark_options_toggle.click()

    dialog._refresh_benchmark_model_list(cached=_MANY_MODELS)
    assert geometry() == before, "more installed models moved Run/Cancel"

    long_path = tmp_path / ("a_rather_long_recording_name_" * 6 + ".wav")
    long_path.write_bytes(b"RIFF")
    dialog._set_benchmark_audio_path(str(long_path))
    assert geometry() == before, "a long audio path moved Run/Cancel"
    window.hide()


def test_a_long_audio_path_moves_nothing_below_it(tmp_path):
    """The status line under the audio field wrapped to a second line, and
    every row below it -- the model list, the case list -- moved down 9 px."""
    dialog, app, window = _shown_window(tmp_path, ["large-v3", "large-v3-turbo"])
    label = dialog.benchmark_audio_status_label
    models = dialog.benchmark_models_list

    def geometry():
        _settle(app)
        return (label.height(), _rect_in(window, models).top())

    before = geometry()
    long_path = tmp_path / ("a_rather_long_recording_name_" * 6 + ".wav")
    long_path.write_bytes(b"RIFF")
    dialog._set_benchmark_audio_path(str(long_path))

    assert geometry() == before
    assert label.toolTip() == label.text()
    window.hide()


def test_the_audio_line_says_why_a_typed_path_cannot_run(tmp_path):
    """Typing a path left the line at "No audio sample selected." while Run
    stayed disabled, so nothing said what was wrong with the path."""
    dialog, app, _window = _shown_window(tmp_path, ["large-v3"])
    label = dialog.benchmark_audio_status_label

    assert label.text() == "No audio sample selected."

    missing = tmp_path / "missing.wav"
    dialog.benchmark_audio_edit.setText(str(missing))

    assert "not found" in label.text().lower()
    assert dialog.run_benchmark_button.isEnabled() is False

    present = tmp_path / "sample.wav"
    present.write_bytes(b"RIFF")
    dialog.benchmark_audio_edit.setText(str(present))

    assert label.text() == f"Selected: {present}"
    assert dialog.run_benchmark_button.isEnabled() is True

    dialog.benchmark_audio_edit.setText("")

    assert label.text() == "No audio sample selected."
    assert dialog.run_benchmark_button.isEnabled() is False
    _ = app


def test_a_quoted_path_from_explorer_is_accepted_and_used_unquoted(
    monkeypatch, tmp_path
):
    """Explorer's "Copy as path" wraps the path in double quotes, and the
    quoted text is no file: the line said "File not found" and Run stayed
    disabled for a file that exists."""
    seen: dict[str, object] = {}

    def _fake_run(**kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr("stt_app.settings_dialog.run_benchmark_cases", _fake_run)
    monkeypatch.setattr(
        "stt_app.settings_dialog_benchmark.collect_benchmark_environment",
        lambda: None,
    )
    dialog, app, _window = _shown_window(tmp_path, ["large-v3"])
    present = tmp_path / "sample.wav"
    present.write_bytes(b"RIFF")

    dialog.benchmark_audio_edit.setText(f' "{present}" ')

    assert dialog.benchmark_audio_status_label.text() == f"Selected: {present}"
    assert dialog.run_benchmark_button.isEnabled() is True

    dialog._run_local_benchmark()
    thread = dialog._active_benchmark_thread
    if thread is not None:
        thread.join(5)
    _settle(app)

    assert seen.get("audio_path") == str(present)
    _ = app


# The whole local roster, one case each at the default ONNX device.
_WHOLE_ROSTER = list(VALID_MODEL_SIZES)
assert len(_WHOLE_ROSTER) == 10


def _whole_rows_in_view(table: QtWidgets.QTableWidget) -> int:
    """How many case rows the table can show at once, whole."""
    return table.viewport().height() // table.rowHeight(0)


def _first_open(tmp_path, models):
    """The window as the button opens it the first time, on these models."""
    dialog, app = _dialog(tmp_path, models)
    dialog._known_cached_models = lambda cached=None: list(models)
    dialog._open_benchmark_window()
    _settle(app)
    return dialog, app, dialog.benchmark_window


@pytest.mark.platform_dependent
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_a_first_window_shows_ten_case_rows_when_the_screen_has_the_room(
    point_size: float, tmp_path
):
    """Owner's screenshot: eight cases in a table fixed at six rows, two of
    them behind a scroll bar in a window with height to spare."""
    with _AppFont(point_size):
        dialog, app, window = _first_open(tmp_path, _WHOLE_ROSTER)
        table = dialog.benchmark_plan_table
        available = dialog._available_dialog_size().height()
        rows = _whole_rows_in_view(table)
        height = window.height()
        window.hide()
    if rows < 10 and height >= available:
        pytest.skip(f"the window reached the screen's {available} px with {rows} rows")
    assert rows >= 10
    assert table.verticalScrollBar().isVisible() is False
    _ = app


def test_the_case_table_takes_the_height_the_window_is_given(tmp_path):
    dialog, app, window = _shown_window(tmp_path, _WHOLE_ROSTER)
    table = dialog.benchmark_plan_table
    available = dialog._available_dialog_size().height()
    if available < 1100:
        pytest.skip(f"the screen allows {available} px of window height")
    # Both heights are above what the setup area asks for with the whole
    # roster (822 px at ten models and 9 pt); below it the list of models
    # is served first and the table keeps its four rows.
    window.resize(860, 900)
    _settle(app)
    shorter = table.height()
    window.resize(860, 1100)
    _settle(app)

    assert table.height() == shorter + 200
    assert window.maximumHeight() > available
    assert window.windowFlags() & QtCore.Qt.WindowMaximizeButtonHint
    window.hide()


def test_the_case_table_scrolls_by_whole_rows_only_when_they_do_not_fit(tmp_path):
    """Scrolled by pixel, a wheel notch moved 17 px against 20 px rows and
    left the top row cut; and the bar stood beside the column titles."""
    dialog, app, window = _shown_window(tmp_path, ["large-v3", "large-v3-turbo"])
    table = dialog.benchmark_plan_table
    bar = table.verticalScrollBar()

    assert bar.isVisible() is False
    assert table.verticalScrollMode() == QtWidgets.QAbstractItemView.ScrollPerItem

    dialog._refresh_benchmark_model_list(cached=_WHOLE_ROSTER * 3)
    window.resize(window.minimumSize())
    _settle(app)

    assert table.rowCount() > _whole_rows_in_view(table)
    assert bar.isVisible() is True
    bar_top = bar.mapTo(table, QtCore.QPoint(0, 0)).y()
    header = table.horizontalHeader()
    assert bar_top >= header.mapTo(table, QtCore.QPoint(0, header.height())).y()
    window.hide()


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_show_results_fits_the_footer_at_the_minimum_window_and_never_moves(
    point_size: float, tmp_path
):
    """The footer holds Run, Cancel and, at the far end, Show Results. At the
    window's minimum size no caption may be cut or overlap a neighbour, and
    enabling the button after a run must move none of the three."""
    with _AppFont(point_size) as app:
        dialog, _ = _dialog(tmp_path, ["large-v3", "large-v3-turbo"])
        window = dialog.benchmark_window
        window.resize(window.minimumSize())
        window.show()
        _settle(app)
        buttons = (
            dialog.run_benchmark_button,
            dialog.cancel_benchmark_button,
            dialog.show_benchmark_results_button,
        )

        def geometry():
            _settle(app)
            return [_rect_in(window, button) for button in buttons]

        before = geometry()
        dialog._last_finished_benchmark_entry = object()
        dialog._update_benchmark_actions()
        after = geometry()
        dialog._last_finished_benchmark_entry = None
        window.hide()

    assert before == after
    for rect, button in zip(after, buttons, strict=True):
        assert rect.width() >= button.sizeHint().width(), button.text()
        assert window.rect().contains(rect), button.text()
    assert after[0].right() < after[1].left() < after[1].right() < after[2].left()


def _caption_fits(dialog) -> list[str]:
    """What is wrong with the Cases caption and the page's width, if anything."""
    scroll = dialog.benchmark_setup_scroll
    label = dialog.benchmark_plan_caption_label
    problems = []
    sideways = scroll.horizontalScrollBar().maximum()
    if sideways != 0:
        problems.append(f"page scrolls sideways {sideways} px")
    if label.height() < label.heightForWidth(label.width()):
        problems.append(f"caption {label.text()!r} cut: {label.height()} px high")
    return problems


@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_cases_caption_fits_the_minimum_window_in_every_state(
    point_size: float, monkeypatch, tmp_path
):
    """At 13.5 pt and 680x560 the idle caption ("... To run, choose an audio
    file and tick a model.") needed 477 px beside the progress bar's reserved
    170 px, and the page scrolled sideways by 49 px."""
    seen: dict[str, list[str]] = {}
    models = ["large-v3", "granite-5.0-470m-turboctc-multi"]

    def _fake_run(**kwargs):
        kwargs["progress_callback"](f"[Case 2/2] {models[1]} (auto/onnx)")
        kwargs["progress_callback"]("Loading local ONNX model...")
        _settle(app)
        seen["running"] = _caption_fits(dialog)
        return [_case(models[0], "cpu"), _case(models[1], "cpu")]

    monkeypatch.setattr("stt_app.settings_dialog.run_benchmark_cases", _fake_run)
    with _AppFont(point_size) as app:
        dialog, _ = _armed_dialog(monkeypatch, tmp_path, models)
        window = dialog.benchmark_window
        window.resize(window.minimumSize())
        window.show()
        audio = dialog._benchmark_audio_path()
        dialog._set_all_benchmark_models_checked(False)
        dialog._set_benchmark_audio_path("")
        _settle(app)
        seen["idle without selection"] = _caption_fits(dialog)
        dialog._set_all_benchmark_models_checked(True)
        dialog._set_benchmark_audio_path(audio)
        _settle(app)
        seen["idle with selection"] = _caption_fits(dialog)
        dialog._run_local_benchmark()
        _settle(app)
        seen["finished"] = _caption_fits(dialog)
        window.hide()

    assert len(seen) == 4, seen
    assert {state: problems for state, problems in seen.items() if problems} == {}
