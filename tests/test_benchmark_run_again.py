"""The Run Benchmark window starts from a run the user already made.

It opened with fixed defaults in every session (int8, Auto, one run, beam 5,
Auto language, warm-up on, VAD off, no audio), so repeating a run meant
setting seven controls and the file again from memory; and a stored run
offered no way back into the Run window at all.
"""

from __future__ import annotations

import threading

import pytest
from test_benchmark_results_ux import _history_dialog, _stored_entry
from test_settings_dialog_general_ux import _AppFont

from stt_app.settings_dialog_helpers import local_model_short_label

_INSTALLED = ["large-v3-turbo"]

_PREVIOUS_OPTIONS = {
    "compute_type": "float16",
    "webgpu_devices": ["webgpu", "dml", "cpu"],
    "runs": 3,
    "beam_size": 2,
    "language": "de",
    "vad_filter": True,
    "warmup": False,
}

_PREVIOUS_ON_SCREEN = {
    "compute_type": "float16",
    "onnx_device": "all",
    "runs": 3,
    "beam_size": 2,
    "language": "de",
    "vad": True,
    "warmup": False,
}


def _entry(label: str, **options):
    entry = _stored_entry(label)
    entry.summary = f"Benchmark summary:\n{label}"
    for name, value in options.items():
        setattr(entry.options, name, value)
    return entry


def _options_on_screen(dialog) -> dict[str, object]:
    return {
        "compute_type": dialog.benchmark_compute_type_combo.currentData(),
        "onnx_device": dialog.benchmark_webgpu_device_combo.currentData(),
        "runs": dialog.benchmark_runs_spin.value(),
        "beam_size": dialog.benchmark_beam_size_spin.value(),
        "language": dialog.benchmark_language_combo.currentData(),
        "vad": dialog.benchmark_vad_checkbox.isChecked(),
        "warmup": dialog.benchmark_warmup_checkbox.isChecked(),
    }


def _with_installed_models(dialog):
    dialog._known_cached_models = lambda _cached=None: list(_INSTALLED)
    return dialog


def test_the_run_window_opens_with_the_last_runs_options_after_a_restart(tmp_path):
    audio = tmp_path / "sample.wav"
    audio.write_bytes(b"RIFF")
    older = _entry("older run", runs=2)
    newest = _entry("newest run", audio_path=str(audio), **_PREVIOUS_OPTIONS)
    _history_dialog(tmp_path, [older, newest])

    # A new dialog on the same history file is the app after a restart.
    dialog, app = _history_dialog(tmp_path, [])
    _with_installed_models(dialog)
    dialog._open_benchmark_window()
    app.processEvents()

    assert _options_on_screen(dialog) == _PREVIOUS_ON_SCREEN
    assert dialog._benchmark_audio_path() == str(audio)
    # The models keep the first open's default (every installed model):
    # the previous run's selection is what Run Again... restores.
    assert dialog._selected_benchmark_model_names() == _INSTALLED
    assert dialog._active_benchmark_thread is None

    # Only the first open: an edit survives closing and reopening.
    dialog.benchmark_runs_spin.setValue(7)
    dialog.benchmark_window.hide()
    dialog._open_benchmark_window()
    assert dialog.benchmark_runs_spin.value() == 7
    dialog.benchmark_window.hide()


def test_a_previous_audio_file_that_is_gone_is_not_filled_in(tmp_path):
    newest = _entry("newest run", audio_path=str(tmp_path / "gone.wav"))
    dialog, app = _history_dialog(tmp_path, [newest])
    _with_installed_models(dialog)

    dialog._open_benchmark_window()

    assert dialog._benchmark_audio_path() == ""
    dialog.benchmark_window.hide()
    _ = app


def test_run_again_fills_the_run_window_with_that_runs_choices(tmp_path):
    audio = tmp_path / "sample.wav"
    audio.write_bytes(b"RIFF")
    picked = _entry(
        "picked run",
        audio_path=str(audio),
        # Installed, three retired (all moved to Large v3 Turbo), offered but
        # not installed.
        model_names=[
            "large-v3-turbo",
            "tiny",
            "small",
            "distil-large-v3.5",
            "large-v3",
        ],
        **_PREVIOUS_OPTIONS,
    )
    # Newer, so it is what the first open would fill in.
    newer = _entry("newer run", runs=5, compute_type="int8")
    dialog, app = _history_dialog(tmp_path, [picked, newer])
    _with_installed_models(dialog)
    table = dialog.benchmark_history_list
    table.setCurrentRow(dialog._benchmark_history_row_of(picked.identity_key()))
    assert dialog.run_benchmark_again_button.isEnabled() is True

    dialog.run_benchmark_again_button.click()
    app.processEvents()

    assert dialog.benchmark_window.isVisible() is True
    assert dialog._active_benchmark_thread is None
    assert _options_on_screen(dialog) == _PREVIOUS_ON_SCREEN
    assert dialog._benchmark_audio_path() == str(audio)
    assert dialog._selected_benchmark_model_names() == ["large-v3-turbo"]
    assert dialog.benchmark_options_box.isVisibleTo(dialog.benchmark_window)
    note = dialog.benchmark_window_status_label.text()
    turbo = local_model_short_label("large-v3-turbo")
    for retired in ("tiny", "small", "distil-large-v3.5"):
        assert (
            f"{local_model_short_label(retired)} (no longer offered; its successor "
            f"is {turbo})"
        ) in note, note
    assert f"{local_model_short_label('large-v3')} (not installed)" in note
    assert note.count("(not installed)") == 1, note
    # Everything stays editable.
    assert dialog.benchmark_models_list.isEnabled() is True
    assert dialog.benchmark_runs_spin.isEnabled() is True
    dialog.benchmark_window.hide()


# What the owner's 0.9.0 run of 2026-08-26 measured: retired models with a
# successor, two without one, and models offered today.
_RUN_OF_0_9_0 = [
    "tiny",
    "base",
    "small",
    "medium",
    "large-v3",
    "large-v3-turbo",
    "cohere-transcribe-03-2026",
    "granite-4.0-1b-speech",
    "granite-speech-4.1-2b",
    "granite-speech-4.1-2b-plus",
    "granite-speech-4.1-2b-nar",
    "nemotron-3.5-asr-streaming-0.6b-int4",
    "parakeet-tdt-0.6b-v3",
    "canary-1b-v2",
]


def test_a_model_no_roster_offers_is_never_called_not_installed(tmp_path):
    """Two Granite 4.1 variants have no successor and were reported as
    "(not installed)", which no download could change."""
    picked = _entry("picked run", model_names=list(_RUN_OF_0_9_0))
    dialog, app = _history_dialog(tmp_path, [picked])
    _with_installed_models(dialog)

    dialog._run_benchmark_again(picked)
    app.processEvents()

    note = dialog.benchmark_window_status_label.text()
    for name in ("granite-speech-4.1-2b-plus", "granite-speech-4.1-2b-nar"):
        assert f"{local_model_short_label(name)} (no longer offered)" in note, note
    # Offered today and simply not on this disk.
    assert f"{local_model_short_label('large-v3')} (not installed)" in note
    # Large v3, Cohere, Nemotron and Parakeet.
    assert note.count("(not installed)") == 4, note
    dialog.benchmark_window.hide()


@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_run_again_note_shows_whole(point_size, tmp_path):
    """The note the reader's click produced was cut to its two reserved
    lines (the 0.9.0 run's needed 168 px at 13.5 pt and got 58), the rest
    only in a tooltip."""
    picked = _entry("picked run", model_names=list(_RUN_OF_0_9_0))
    with _AppFont(point_size) as app:
        dialog, _ = _history_dialog(tmp_path, [picked])
        _with_installed_models(dialog)
        dialog._run_benchmark_again(picked)
        for _ in range(10):
            app.processEvents()
        label = dialog.benchmark_window_status_label
        shown, needed = label.height(), label.heightForWidth(label.width())
        tooltip = label.toolTip()
        dialog.benchmark_window.hide()

    assert shown >= needed, (point_size, shown, needed)
    assert tooltip == ""


def test_run_again_from_a_results_window_and_not_during_a_run(tmp_path):
    picked = _entry("picked run", model_names=["large-v3-turbo"], **_PREVIOUS_OPTIONS)
    dialog, app = _history_dialog(tmp_path, [picked])
    _with_installed_models(dialog)
    dialog._open_benchmark_results_window(picked)
    window = dialog._benchmark_result_windows[picked.identity_key()]

    dialog._active_benchmark_thread = threading.Thread(target=lambda: None)
    dialog._update_benchmark_actions()
    assert window.run_again_button.isEnabled() is False
    assert dialog.run_benchmark_again_button.isEnabled() is False

    dialog._active_benchmark_thread = None
    dialog._update_benchmark_actions()
    assert window.run_again_button.isEnabled() is True
    window.run_again_button.click()
    app.processEvents()

    assert dialog.benchmark_window.isVisible() is True
    assert _options_on_screen(dialog) == _PREVIOUS_ON_SCREEN
    assert dialog._selected_benchmark_model_names() == ["large-v3-turbo"]
    dialog._close_all_benchmark_results_windows()
    dialog.benchmark_window.hide()


def test_run_again_fills_in_what_the_run_asked_for_not_what_ran(tmp_path):
    """A case stores the request and the runtime's answer (CTranslate2 loads
    int8 as int8_float32 on a CPU; Auto resolved to the CPU). Run Again
    repeats the request, which the run's options hold."""
    picked = _entry(
        "picked run",
        model_names=["large-v3-turbo"],
        compute_type="int8",
        webgpu_devices=["auto"],
    )
    for case in picked.cases:
        case.requested_device = "auto"
        case.device = "cpu"
        case.requested_compute_type = "int8"
        case.compute_type = "int8_float32"
    dialog, app = _history_dialog(tmp_path, [picked])
    _with_installed_models(dialog)

    dialog._run_benchmark_again(picked)
    app.processEvents()

    screen = _options_on_screen(dialog)
    assert screen["compute_type"] == "int8"
    assert screen["onnx_device"] == "auto"
    dialog.benchmark_window.hide()
