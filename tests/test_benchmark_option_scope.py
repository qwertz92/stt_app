"""Each Run option says which of the selected models it changes.

The notes were fixed sentences about runtimes ("Decoder search width for
faster-whisper"), so with Parakeet and Granite CTC selected Beam Size, Compute
Type, ONNX Device, Language and VAD all looked as if they changed the run, and
none of them did.
"""

from __future__ import annotations

import threading

import pytest
from PySide6 import QtCore
from test_benchmark_run_progress import _dialog

from stt_app.config import (
    GRANITE_CTC_MODEL_SIZE,
    NEMOTRON_MODEL_SIZE,
    PARAKEET_MODEL_SIZE,
)
from stt_app.local_benchmark import benchmark_option_applies
from stt_app.settings_dialog_helpers import local_model_short_label

_SCOPED = ("compute_type", "onnx_device", "beam_size", "language", "vad_filter")


def _controls(dialog) -> dict[str, object]:
    return {
        option: scope.control
        for option, scope in dialog._benchmark_option_scopes.items()
    }


def _notes(dialog) -> dict[str, str]:
    return {
        option: scope.note.text()
        for option, scope in dialog._benchmark_option_scopes.items()
    }


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (
            "large-v3-turbo",
            {"compute_type", "beam_size", "language", "vad_filter"},
        ),
        ("cohere-transcribe-03-2026", {"onnx_device", "language"}),
        (NEMOTRON_MODEL_SIZE, {"onnx_device", "language", "vad_filter"}),
        (PARAKEET_MODEL_SIZE, set()),
        (GRANITE_CTC_MODEL_SIZE, set()),
    ],
)
def test_which_runtime_each_option_reaches(model, expected):
    assert {
        option for option in _SCOPED if benchmark_option_applies(option, model)
    } == expected


def test_options_no_selected_model_uses_are_disabled_with_the_reason(tmp_path):
    dialog, app = _dialog(tmp_path, [PARAKEET_MODEL_SIZE, GRANITE_CTC_MODEL_SIZE])

    controls = _controls(dialog)
    notes = _notes(dialog)
    for option in _SCOPED:
        assert controls[option].isEnabled() is False, option
        assert notes[option].startswith("No selected model uses this."), option
    assert "Only Whisper models use it" in notes["beam_size"]
    assert "Whisper models pick their device themselves" in notes["onnx_device"]
    # Runs and warm-up reach every model.
    assert dialog.benchmark_runs_spin.isEnabled() is True
    assert dialog.benchmark_warmup_checkbox.isEnabled() is True
    _ = app


def test_each_note_names_the_selected_models_it_changes(tmp_path):
    dialog, app = _dialog(tmp_path, ["large-v3-turbo", "cohere-transcribe-03-2026"])
    turbo = local_model_short_label("large-v3-turbo")
    cohere = local_model_short_label("cohere-transcribe-03-2026")

    notes = _notes(dialog)
    assert notes["compute_type"].endswith(f"Affects {turbo}.")
    assert notes["beam_size"].endswith(f"Affects {turbo}.")
    assert notes["vad_filter"].endswith(f"Affects {turbo}.")
    assert f"Affects {cohere}." in notes["onnx_device"]
    # A mixed selection still says what the Whisper model does with the
    # device: without it the note read as if Large v3 Turbo ran wherever
    # ONNX Device pointed.
    assert "Whisper models pick their device themselves" in notes["onnx_device"]
    assert notes["language"].endswith("Affects all selected models.")
    assert all(control.isEnabled() for control in _controls(dialog).values())

    # A tick changes the notes and the enabled states at once.
    dialog.benchmark_models_list.item(0).setCheckState(QtCore.Qt.Unchecked)
    app.processEvents()

    assert _controls(dialog)["beam_size"].isEnabled() is False
    assert _controls(dialog)["onnx_device"].isEnabled() is True
    _ = app


def test_a_run_disables_every_option_and_its_end_restores_the_scope(tmp_path):
    dialog, app = _dialog(tmp_path, [PARAKEET_MODEL_SIZE, "large-v3-turbo"])
    dialog._active_benchmark_thread = threading.Thread(target=lambda: None)
    dialog._update_benchmark_actions()

    assert not any(control.isEnabled() for control in _controls(dialog).values())

    dialog._active_benchmark_thread = None
    dialog._update_benchmark_actions()

    controls = _controls(dialog)
    assert controls["beam_size"].isEnabled() is True
    assert controls["onnx_device"].isEnabled() is False
    _ = app
