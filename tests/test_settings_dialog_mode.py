import dataclasses
import gc
import io
import json
import logging
import os
import sys
import threading
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import FakeHotkeyManager, make_controller
from PySide6 import QtCore, QtGui, QtTest, QtWidgets

import stt_app.controller as controller_module
import stt_app.settings_dialog as settings_dialog_module
import stt_app.settings_dialog_import as settings_dialog_import_module
from stt_app import clipboard_copy, local_model_download, persistence
from stt_app.app_paths import debug_audio_path
from stt_app.benchmark_history import (
    BenchmarkHistoryEntry,
    BenchmarkHistoryStore,
    BenchmarkOptions,
)
from stt_app.config import (
    LOCAL_BATCH_ONLY_MODELS,
    LOCAL_STREAMING_MODEL_NAME,
    NEMOTRON_MODEL_SIZE,
    OPENAI_MODELS,
    STREAMING_ENGINES,
    VALID_MODEL_SIZES,
    streaming_engines_phrase,
    supports_streaming,
)
from stt_app.last_recording_store import LastRecordingStore
from stt_app.local_benchmark import BenchmarkCase, BenchmarkRun
from stt_app.persistence import backup_path
from stt_app.secret_store import KeyringSecretStore, PartialCredentialChangeError
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_dialog_helpers import local_model_short_label
from stt_app.settings_store import CURRENT_SCHEMA_VERSION, AppSettings, SettingsStore
from stt_app.transcriber.base import TranscriptionError
from stt_app.transcriber.factory import create_transcriber
from stt_app.transcript_history import (
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
    unsaved_transcript_failure,
)
from stt_app.update_checker import UpdateCheckResult


class _FakeSettingsStore:
    def __init__(self, settings: AppSettings):
        self._settings = settings
        self.saved: AppSettings | None = None

    def load(self) -> AppSettings:
        return self._settings

    def save(self, settings: AppSettings) -> None:
        self.saved = settings
        # A real store's `load` returns what `save` last wrote, and the save
        # path reads the file back to merge the dialog's edits onto it. A fake
        # that kept answering with the constructor's object made a second save
        # in one test see disk as if the first had never happened.
        self._settings = settings


class _FakeSecretStore:
    def __init__(self, *providers_with_keys: str):
        # A key for a provider: without one the model note is replaced by
        # the missing-key warning.
        self._values: dict[str, str] = dict.fromkeys(providers_with_keys, "stored")

    def set_api_key(self, provider: str, key: str) -> None:
        self._values[provider] = key

    def get_api_key(self, provider: str) -> str | None:
        return self._values.get(provider)


class _FakeLogger:
    def diagnostics_text(self) -> str:
        return "diag"


class _FakeClipboard:
    def __init__(self) -> None:
        self.value = ""

    def setText(self, text: str) -> None:
        self.value = text

    def text(self) -> str:
        return self.value


class _FakeLocalModelInventoryStore:
    def __init__(self, values: dict[str, list[str]] | None = None):
        self.values = {
            str(model_dir).strip(): list(models)
            for model_dir, models in (values or {}).items()
        }
        self.saved: list[tuple[str, list[str]]] = []

    def load_cached_models(self, model_dir: str = "") -> list[str] | None:
        key = str(model_dir or "").strip()
        if key not in self.values:
            return None
        return list(self.values[key])

    def save_cached_models(self, model_dir: str, cached_models: list[str]) -> None:
        key = str(model_dir or "").strip()
        self.values[key] = list(cached_models)
        self.saved.append((key, list(cached_models)))

    def clear_cached_models(self, model_dir: str = "") -> None:
        self.values.pop(str(model_dir or "").strip(), None)


class _ImmediateThread:
    def __init__(self, target, name=None, daemon=None):
        self._target = target

    def start(self):
        self._target()


class _IdleThread:
    def __init__(self, target, name=None, daemon=None):
        self._target = target

    def start(self):
        return None


class _CompletedDownloadProcess:
    returncode = 0

    def poll(self):
        return self.returncode

    def communicate(self):
        return "", ""


class _BlockingDownloadProcess:
    def __init__(self, release_event: threading.Event):
        self._release_event = release_event
        self.returncode: int | None = None
        self.terminated = False

    def poll(self):
        if self.returncode is None and self._release_event.is_set():
            self.returncode = 0
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15
        self._release_event.set()

    def wait(self, timeout=None):
        self._release_event.wait(timeout=timeout)
        return self.returncode

    def kill(self):
        self.terminate()

    def communicate(self):
        return "", ""


def _select_local_model_names(dialog: SettingsDialog, *model_names: str) -> None:
    selected = set(model_names)
    for index in range(dialog.local_models_list.count()):
        item = dialog.local_models_list.item(index)
        item.setSelected(str(item.data(QtCore.Qt.UserRole) or "") in selected)


def _wait_for_qt(
    condition: Callable[[], bool], failure: str, *, timeout_ms: int = 15000
) -> None:
    deadline = time.monotonic() + timeout_ms / 1000
    while not condition():
        if time.monotonic() >= deadline:
            pytest.fail(failure)
        QtTest.QTest.qWait(10)


def _wait_for_local_models(
    dialog: SettingsDialog,
    *model_names: str,
    cached: bool | None = None,
    timeout_ms: int = 15000,
) -> None:
    """Wait for the requested model rows and, if specified, their cached flags."""
    expected = set(model_names)

    def models_rendered() -> bool:
        states: dict[str, bool] = {}
        for index in range(dialog.local_models_list.count()):
            item = dialog.local_models_list.item(index)
            if item is None:
                continue
            name = str(item.data(QtCore.Qt.UserRole) or "")
            states[name] = bool(item.data(QtCore.Qt.UserRole + 1))
        return expected.issubset(states) and (
            cached is None or all(states[name] == cached for name in expected)
        )

    _wait_for_qt(
        models_rendered,
        f"Local models {sorted(expected)} were not rendered in time (cached={cached}).",
        timeout_ms=timeout_ms,
    )


def _wait_for_the_deferred_local_refresh(
    dialog: SettingsDialog, *, scan_finishes: bool = True, timeout_ms: int = 15000
) -> None:
    """Wait until the dialog's deferred inventory refresh has fired and run.

    Selecting the Models or Benchmark tab arms a single-shot timer
    (`_LOCAL_MODEL_AUTO_REFRESH_DELAY_MS`) that requests the scan. With
    ``scan_finishes`` the wait also covers the scan thread; a test that
    installs `_IdleThread` (a scan that never completes) passes False.
    """
    _wait_for_qt(
        lambda: (
            not dialog._deferred_local_model_refresh_pending
            and not dialog._deferred_local_model_refresh_timer.isActive()
            and (not scan_finishes or dialog._active_local_model_scan_thread is None)
        ),
        "The deferred local model refresh did not run in time.",
        timeout_ms=timeout_ms,
    )


@pytest.fixture(autouse=True)
def _a_short_deferred_local_refresh_delay(monkeypatch):
    """The 150 ms the app waits before the tab-selection scan is a latency
    choice, not behaviour any test here asserts; every test that needs the
    scan waits for the refresh itself, not for the clock."""
    monkeypatch.setattr(
        settings_dialog_module, "_LOCAL_MODEL_AUTO_REFRESH_DELAY_MS", 10
    )


@pytest.fixture(autouse=True)
def _close_top_level_windows_after_test():
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.clear()
    yield
    app = QtWidgets.QApplication.instance()
    if app is None:
        settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
        settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.clear()
        return
    for widget in list(app.topLevelWidgets()):
        widget.close()
        widget.deleteLater()
    app.processEvents()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.clear()


def _combo_data(combo: QtWidgets.QComboBox) -> list[str]:
    return [str(combo.itemData(i)) for i in range(combo.count())]


def _combo_item_enabled(combo: QtWidgets.QComboBox, value: str) -> bool:
    """Whether ``value`` is offered *and* selectable.

    A missing entry raises instead of returning False. "Offered but greyed
    out" and "gone entirely" are different behaviours, and folding them
    together let every `is False` assertion keep passing if the option
    disappeared -- which is a regression, not the state being asserted.
    """
    idx = combo.findData(value)
    assert idx >= 0, f"{value!r} is not offered at all: {_combo_data(combo)}"
    item = combo.model().item(idx)
    assert item is not None, f"{value!r} has no model item"
    return bool(item.isEnabled())


def _combo_offers(combo: QtWidgets.QComboBox, value: str) -> bool:
    """Whether ``value`` appears in the combo at all.

    The language combo *removes* modes a model cannot do, while the mode combo
    *disables* them -- two different behaviours that need two different
    assertions. Using the enabled check for both hid that distinction.
    """
    return combo.findData(value) >= 0


def _combo_text_for_data(combo: QtWidgets.QComboBox, value: str) -> str:
    idx = combo.findData(value)
    assert idx >= 0
    return combo.itemText(idx)


def _history_entry(text: str) -> TranscriptHistoryEntry:
    return TranscriptHistoryEntry.new(
        text=text,
        engine="local",
        model="large-v3",
        mode="batch",
    )


def _send_wheel_event(widget: QtWidgets.QWidget) -> None:
    center = widget.rect().center()
    event = QtGui.QWheelEvent(
        QtCore.QPointF(center),
        QtCore.QPointF(widget.mapToGlobal(center)),
        QtCore.QPoint(),
        QtCore.QPoint(0, 120),
        QtCore.Qt.NoButton,
        QtCore.Qt.NoModifier,
        QtCore.Qt.ScrollUpdate,
        False,
    )
    QtWidgets.QApplication.sendEvent(widget, event)


def _dialog_for(settings: AppSettings, store=None) -> SettingsDialog:
    return SettingsDialog(
        settings_store=store or _FakeSettingsStore(settings),
        secret_store=_FakeSecretStore("groq", "openai", "assemblyai", "deepgram"),
        app_logger=_FakeLogger(),
    )


def _engine_row_hidden(dialog: SettingsDialog, engine: str) -> bool:
    index = dialog.engine_combo.findData(engine)
    assert index >= 0, f"{engine!r} is not in the engine combo at all"
    return bool(dialog.engine_combo.view().isRowHidden(index))


def test_streaming_mode_is_selectable_and_persisted():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(mode="batch", model_size="large-v3"))
    dialog = _dialog_for(store.load(), store)

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("streaming"))
    dialog._save()

    assert store.saved is not None
    assert store.saved.mode == "streaming"
    _ = app


@pytest.mark.parametrize(
    ("engine", "model_size"),
    [
        ("groq", "large-v3"),
        ("openai", "large-v3"),
        ("local", "parakeet-tdt-0.6b-v3"),
        ("local", "cohere-transcribe-03-2026"),
    ],
)
def test_streaming_stays_selectable_whatever_engine_and_model(engine, model_size):
    """Mode is chosen first and filters the engine and model lists; a greyed-out
    Streaming entry with its reason in a tooltip was a dead end for a user on a
    batch-only model (owner's request 2026-11-24)."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(AppSettings(engine=engine, model_size=model_size))

    assert _combo_item_enabled(dialog.mode_combo, "streaming") is True
    _ = app


def test_streaming_mode_lists_only_local_models_that_can_stream():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(
        AppSettings(engine="local", mode="batch", model_size=NEMOTRON_MODEL_SIZE)
    )
    every_model = [
        value for value in _combo_data(dialog.model_combo) if value != "None"
    ]
    assert set(LOCAL_BATCH_ONLY_MODELS) <= set(every_model)

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("streaming"))

    offered = [value for value in _combo_data(dialog.model_combo) if value != "None"]
    assert offered == [
        value for value in every_model if supports_streaming("local", value)
    ]
    assert NEMOTRON_MODEL_SIZE in offered
    assert dialog.model_combo.currentData() == NEMOTRON_MODEL_SIZE
    note = dialog.mode_hint_label.text()
    assert "Only engines and models that can stream are listed" in note

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("batch"))

    assert [v for v in _combo_data(dialog.model_combo) if v != "None"] == every_model
    _ = app


def test_streaming_mode_hides_engines_that_cannot_stream():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(
        AppSettings(engine="local", mode="batch", model_size="large-v3")
    )
    assert _engine_row_hidden(dialog, "groq") is False

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("streaming"))

    for engine in STREAMING_ENGINES:
        assert _engine_row_hidden(dialog, engine) is False, engine
        assert _combo_item_enabled(dialog.engine_combo, engine) is True, engine
    for engine in ("groq", "openai", "azure", "custom"):
        assert _engine_row_hidden(dialog, engine) is True, engine
        # Disabled as well: a hidden row is still reached by the arrow keys
        # and the wheel on a closed combo, a disabled one is skipped.
        assert _combo_item_enabled(dialog.engine_combo, engine) is False, engine

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("batch"))

    assert _engine_row_hidden(dialog, "groq") is False
    assert _combo_item_enabled(dialog.engine_combo, "groq") is True
    _ = app


def test_the_cannot_stream_note_fits_its_reserved_lines_for_the_longest_name():
    """The note names the model that streams, which made it longer; the area
    under the Model row is reserved for two lines and clips a third."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    offered = [m for m in VALID_MODEL_SIZES if m in LOCAL_BATCH_ONLY_MODELS]
    longest = max(offered, key=lambda model: len(local_model_short_label(model)))
    stored = AppSettings(engine="local", mode="streaming", model_size=longest)
    dialog = _dialog_for(stored, _FakeSettingsStore(stored))
    dialog.show()
    app.processEvents()
    try:
        label = dialog.local_model_runtime_warning_label
        assert "cannot stream" in label.text()
        assert label.heightForWidth(label.width()) <= label.height(), (
            longest,
            label.text(),
        )
    finally:
        dialog.close()
        app.processEvents()


def test_a_saved_local_combination_that_cannot_stream_is_kept_and_flagged():
    """Never switched silently: the old dialog flipped Mode to Batch on open,
    and the next Save wrote that over the stored choice."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    stored = AppSettings(
        engine="local", mode="streaming", model_size="cohere-transcribe-03-2026"
    )
    store = _FakeSettingsStore(stored)
    dialog = _dialog_for(stored, store)

    assert dialog.mode_combo.currentData() == "streaming"
    assert dialog.model_combo.currentData() == "cohere-transcribe-03-2026"
    warning = dialog.local_model_runtime_warning_label.text()
    assert "cannot stream" in warning
    assert local_model_short_label("cohere-transcribe-03-2026") in warning
    # It names the one local model that streams, not just "a model".
    assert LOCAL_STREAMING_MODEL_NAME in warning
    assert "b71c1c" in dialog.local_model_runtime_warning_label.styleSheet()
    # The kept selection is the one batch-only entry still listed.
    offered = set(_combo_data(dialog.model_combo))
    assert offered & set(LOCAL_BATCH_ONLY_MODELS) == {"cohere-transcribe-03-2026"}

    dialog._save()
    assert store.saved is None or store.saved.mode == "streaming"

    dialog.model_combo.setCurrentIndex(dialog.model_combo.findData(NEMOTRON_MODEL_SIZE))
    assert "cannot stream" not in dialog.local_model_runtime_warning_label.text()
    assert "cohere-transcribe-03-2026" not in _combo_data(dialog.model_combo)
    _ = app


def test_a_saved_remote_engine_that_cannot_stream_is_kept_and_flagged():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(AppSettings(engine="groq", mode="streaming"))

    assert dialog.mode_combo.currentData() == "streaming"
    assert dialog.engine_combo.currentData() == "groq"
    assert _engine_row_hidden(dialog, "groq") is False
    note = dialog.remote_model_note_label.text()
    assert "cannot stream" in note
    # The names were a hand-written list that left ElevenLabs out.
    assert streaming_engines_phrase() in note
    assert "b71c1c" in dialog.remote_model_note_label.styleSheet()

    dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("deepgram"))

    assert "cannot stream" not in dialog.remote_model_note_label.text()
    assert _engine_row_hidden(dialog, "groq") is True
    _ = app


def test_remote_streaming_ignores_batch_only_local_model_selection():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(
        AppSettings(
            engine="deepgram",
            mode="streaming",
            model_size="cohere-transcribe-03-2026",
        )
    )

    assert dialog.mode_combo.currentData() == "streaming"
    assert "cannot stream" not in dialog.remote_model_note_label.text()
    _ = app


def test_switching_to_an_engine_that_cannot_stream_keeps_the_mode_and_says_why():
    """It used to flip Mode to Batch without a word."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(
        AppSettings(engine="local", mode="streaming", model_size="large-v3")
    )

    dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("groq"))

    assert dialog.mode_combo.currentData() == "streaming"
    assert "cannot stream" in dialog.remote_model_note_label.text()
    _ = app


def _assemblyai_streaming_dialog(language_mode: str) -> SettingsDialog:
    store = _FakeSettingsStore(
        AppSettings(engine="assemblyai", mode="streaming", language_mode=language_mode)
    )
    return SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )


def test_assemblyai_streaming_offers_exactly_the_realtime_models_languages():
    """Auto (the model code-switches) plus the 32 languages of
    STT-3.7-Realtime's `language_codes` list, whatever the batch model is."""
    from stt_app.config import ASSEMBLYAI_STT_3_7_LANGUAGE_MODES

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _assemblyai_streaming_dialog("de")

    assert tuple(_combo_data(dialog.language_combo)) == (
        ASSEMBLYAI_STT_3_7_LANGUAGE_MODES
    )
    assert dialog.language_combo.currentData() == "de"
    assert dialog.language_combo.isEnabled() is True
    assert _combo_offers(dialog.language_combo, "bg") is False
    _ = app


def test_assemblyai_streaming_names_a_language_it_replaces_with_auto():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _assemblyai_streaming_dialog("bg")

    assert dialog.language_combo.currentData() == "auto"
    note = dialog.language_note_label.text()
    assert "does not offer" in note and "streams in Auto" in note
    # The saved language is remembered, not overwritten by the stand-in.
    assert dialog._language_fallback == ("auto", "bg")
    _ = app


def test_local_webgpu_model_is_batch_only_and_points_at_the_device_row():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(
            engine="local",
            mode="batch",
            model_size="cohere-transcribe-03-2026",
            language_mode="auto",
            keep_onnx_model_loaded=False,
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    # A stored Streaming with this model is kept and flagged instead
    # (`test_a_saved_local_combination_that_cannot_stream_is_kept_and_flagged`).
    assert dialog.model_combo.currentData() == "cohere-transcribe-03-2026"
    assert dialog.mode_combo.currentData() == "batch"
    assert dialog.language_combo.currentData() == "de"
    assert dialog.language_combo.isEnabled() is True
    assert _combo_offers(dialog.language_combo, "auto") is False
    assert _combo_item_enabled(dialog.language_combo, "de") is True
    assert _combo_item_enabled(dialog.language_combo, "en") is True
    assert _combo_item_enabled(dialog.language_combo, "fr") is True
    assert _combo_item_enabled(dialog.language_combo, "ja") is True
    assert "does not provide automatic language detection" in (
        dialog.language_note_label.text()
    )
    assert "ONNX/WebGPU" in dialog.engine_indicator.text()
    assert "Batch mode only" in dialog.local_model_runtime_warning_label.text()
    # The order Auto tries is the ONNX Device row's to state, and a benchmark
    # can change it -- so this note names that row instead of restating a chain
    # that would then be wrong here.
    assert "ONNX Device" in dialog.local_model_runtime_warning_label.text()
    assert "DirectML" not in dialog.local_model_runtime_warning_label.text()
    assert dialog.keep_onnx_model_loaded_checkbox.isChecked() is False
    _ = app


# Over the constant, not a hand-picked subset: naming three of the five left
# both Granite models untested, and a model added to `LOCAL_BATCH_ONLY_MODELS`
# later would inherit no coverage at all.
def test_local_model_labels_show_onnx_precision_tags():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert "[Q4]" in _combo_text_for_data(
        dialog.model_combo,
        "cohere-transcribe-03-2026",
    )
    assert "[Q4]" in _combo_text_for_data(
        dialog.model_combo,
        "granite-speech-5.0-2b",
    )
    assert "[INT8]" in _combo_text_for_data(
        dialog.model_combo,
        "parakeet-tdt-0.6b-v3",
    )
    assert "[INT4]" in _combo_text_for_data(
        dialog.model_combo,
        "nemotron-3.5-asr-streaming-0.6b-int4",
    )
    _ = app


def test_local_model_runtime_note_is_short_and_attached_to_model_choice():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    model_index = dialog.model_combo.findData("granite-speech-5.0-2b")
    assert model_index >= 0
    dialog.model_combo.setCurrentIndex(model_index)

    note_layout = dialog.local_model_runtime_warning_label.parentWidget().layout()
    assert note_layout is not None
    assert note_layout.spacing() == 2
    assert dialog.local_model_runtime_warning_label.isHidden() is False
    warning_text = dialog.local_model_runtime_warning_label.text()
    assert "Batch mode only" in warning_text
    # The device order lives one row down, under ONNX Device, because a
    # benchmark can reorder it and two statements of it would disagree.
    assert "ONNX Device" in warning_text
    assert "Granite 4.1" not in warning_text
    assert "raw ONNX" not in warning_text
    assert len(warning_text) < 180

    _ = app


def test_nemotron_model_enables_true_streaming_and_points_at_the_device_row():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(
            engine="local",
            mode="streaming",
            model_size="nemotron-3.5-asr-streaming-0.6b-int4",
            language_mode="auto",
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.mode_combo.currentData() == "streaming"
    assert _combo_item_enabled(dialog.mode_combo, "streaming") is True
    assert dialog.language_combo.currentData() == "auto"
    assert _combo_item_enabled(dialog.language_combo, "de") is True
    assert _combo_item_enabled(dialog.language_combo, "bg") is True
    assert _combo_item_enabled(dialog.language_combo, "vi") is True
    assert _combo_item_enabled(dialog.language_combo, "et") is True
    assert _combo_offers(dialog.language_combo, "el") is False
    assert "automatic language detection" in dialog.language_note_label.text()
    assert "560 ms streaming" in dialog.engine_indicator.text()
    assert "fixed 560 ms" in dialog.local_model_runtime_warning_label.text()
    # "Auto tries DirectML, then falls back to CPU" is no longer true once a
    # benchmark has measured CPU as faster; the ONNX Device row says it, once.
    assert "ONNX Device" in dialog.local_model_runtime_warning_label.text()
    assert "DirectML" in dialog.local_onnx_device_note_label.text()
    _ = app


def test_switching_assemblyai_mode_updates_language_options():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(engine="assemblyai", mode="batch", language_mode="de")
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    streaming_idx = dialog.mode_combo.findData("streaming")
    dialog.mode_combo.setCurrentIndex(streaming_idx)
    assert _combo_data(dialog.language_combo)[:3] == ["auto", "de", "en"]
    assert dialog.language_combo.currentData() == "de"
    assert dialog.language_combo.isEnabled() is True

    batch_idx = dialog.mode_combo.findData("batch")
    dialog.mode_combo.setCurrentIndex(batch_idx)
    assert _combo_data(dialog.language_combo)[:3] == ["auto", "de", "en"]
    assert dialog.language_combo.isEnabled() is True
    assert _combo_item_enabled(dialog.language_combo, "auto") is True
    assert _combo_item_enabled(dialog.language_combo, "de") is True
    assert _combo_item_enabled(dialog.language_combo, "en") is True
    assert _combo_item_enabled(dialog.language_combo, "ja") is True
    assert _combo_item_enabled(dialog.language_combo, "tr") is True
    assert _combo_offers(dialog.language_combo, "pl") is False
    _ = app


def test_debug_wav_path_is_visible_in_general_tab(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setenv("APPDATA", str(tmp_path))
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    expected = str(tmp_path / "stt_app" / "last_recording.wav")
    assert expected in dialog.save_wav_path_label.text()
    assert "always preserved until transcription finishes" in (
        dialog.save_wav_path_label.text()
    )
    _ = app


def test_remote_model_selector_tracks_selected_provider():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(engine="groq", groq_model="whisper-large-v3")
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.remote_model_combo.currentData() == "whisper-large-v3"

    deepgram_idx = dialog.engine_combo.findData("deepgram")
    dialog.engine_combo.setCurrentIndex(deepgram_idx)

    dialog._save()

    assert store.saved is not None
    assert store.saved.groq_model == "whisper-large-v3"
    assert store.saved.deepgram_model == "nova-3"
    _ = app


def test_assemblyai_streaming_disables_remote_model_combo():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(
            engine="assemblyai",
            mode="streaming",
            assemblyai_model="universal-2",
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore("assemblyai"),
        app_logger=_FakeLogger(),
    )

    assert dialog.remote_model_combo.isEnabled() is False
    assert "AssemblyAI-STT-3.7 Realtime" in dialog.remote_model_note_label.text()
    assert (
        "batch transcription and audio imports" in dialog.remote_model_note_label.text()
    )
    _ = app


def test_groq_language_note_explains_auto_and_hints():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(engine="groq", mode="batch", language_mode="auto")
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert _combo_data(dialog.language_combo)[:3] == ["auto", "de", "en"]
    assert _combo_item_enabled(dialog.language_combo, "fr") is True
    assert _combo_item_enabled(dialog.language_combo, "ja") is True
    assert dialog.language_note_label.isVisibleTo(dialog) is True
    assert "recognition hint" in dialog.language_note_label.text()
    _ = app


def test_elevenlabs_remote_model_note_names_the_streaming_model():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(engine="elevenlabs", mode="batch", language_mode="auto")
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore("elevenlabs"),
        app_logger=_FakeLogger(),
    )

    assert dialog.remote_model_combo.isEnabled() is True
    assert "Streaming uses Scribe v3 Live" in dialog.remote_model_note_label.text()
    assert "language hint" in dialog.language_note_label.text()
    _ = app


def test_elevenlabs_streaming_lists_the_engine_and_offers_only_the_live_model():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(engine="elevenlabs", mode="streaming"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore("elevenlabs"),
        app_logger=_FakeLogger(),
    )

    assert _engine_row_hidden(dialog, "elevenlabs") is False
    assert _combo_data(dialog.remote_model_combo) == ["scribe_v3_live"]
    assert dialog.remote_model_combo.currentText() == "Scribe v3 Live"
    assert dialog.remote_model_combo.isEnabled() is False
    assert "Streaming always uses Scribe v3 Live" in (
        dialog.remote_model_note_label.text()
    )

    # Back to Batch: the batch model list, without the realtime model, and the
    # stored batch choice was never touched by the Streaming view.
    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("batch"))
    assert _combo_data(dialog.remote_model_combo) == ["scribe_v3"]
    assert dialog.remote_model_combo.isEnabled() is True
    dialog._save()
    assert store.saved is not None
    assert store.saved.elevenlabs_model == "scribe_v3"
    _ = app


def test_remote_model_selector_is_visible_on_general_tab():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(engine="openai"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    assert dialog.tabs.currentWidget() is not None
    assert dialog.remote_model_combo.isVisibleTo(dialog.tabs.currentWidget()) is True
    _ = app


def test_history_list_matches_detail_font_and_compact_item_spacing():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert (
        dialog.history_list.font().pointSizeF()
        == dialog.history_detail.font().pointSizeF()
    )
    assert dialog.history_list.uniformItemSizes() is True
    assert "padding: 0px 4px" in dialog.history_list.styleSheet()
    assert dialog.history_list.sizePolicy().verticalPolicy() == (
        QtWidgets.QSizePolicy.Expanding
    )
    assert dialog.history_detail.sizePolicy().verticalPolicy() == (
        QtWidgets.QSizePolicy.Expanding
    )
    assert dialog.history_splitter.orientation() == QtCore.Qt.Vertical
    assert dialog.history_splitter.childrenCollapsible() is False
    assert dialog.history_copy_button.minimumWidth() >= (
        dialog.history_copy_button.sizeHint().width()
    )
    _ = app


def test_settings_history_refresh_preserves_selected_entry_and_scroll(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry(f"entry {index}") for index in range(30)])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog.tabs.setCurrentWidget(dialog._history_tab)
    row_height = dialog._compact_list_item_size(dialog.history_list).height()
    dialog.history_list.setFixedHeight(row_height * 4)
    dialog._refresh_history_list()
    dialog.show()
    app.processEvents()

    item = dialog.history_list.item(10)
    expected_entry = item.data(QtCore.Qt.UserRole)
    item.setSelected(True)
    dialog.history_list.setCurrentItem(item)
    scroll_bar = dialog.history_list.verticalScrollBar()
    scroll_bar.setValue(scroll_bar.maximum())
    scroll_before = scroll_bar.value()

    dialog._refresh_history_list()

    selected = dialog.history_list.selectedItems()
    assert len(selected) == 1
    assert selected[0].data(QtCore.Qt.UserRole) == expected_entry
    assert dialog.history_list.currentItem().data(QtCore.Qt.UserRole) == expected_entry
    if scroll_before > 0:
        assert dialog.history_list.verticalScrollBar().value() == scroll_before
    _ = app


def test_settings_history_list_formats_utc_display_timezone(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(
        [
            TranscriptHistoryEntry(
                created_at="2026-06-24T16:45:00+00:00",
                text="entry",
                engine="local",
                model="large-v3",
                mode="batch",
            )
        ]
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(display_timezone="utc")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store

    dialog._refresh_history_list()

    assert dialog.history_timezone_combo.currentData() == "utc"
    assert (
        dialog.history_list.item(0)
        .text()
        .startswith("2026-06-24 16:45:00 UTC | Local/large-v3")
    )
    _ = app


def test_settings_history_refresh_skips_unchanged_history(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    first = _history_entry("first")
    second = _history_entry("second")
    history_store.save([first, second])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    original_item = dialog.history_list.item(0)

    dialog._refresh_history_list()

    assert dialog.history_list.item(0) is original_item
    _ = app


def test_settings_history_refresh_prepends_new_entries_without_rebuilding_old_items(
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    first = _history_entry("first")
    second = _history_entry("second")
    history_store.save([first, second])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    second_item = dialog.history_list.item(0)

    history_store.save(
        [
            first,
            second,
            _history_entry("third"),
        ]
    )
    dialog._refresh_history_list()

    assert "third" in dialog.history_list.item(0).text()
    assert dialog.history_list.item(1) is second_item
    _ = app


def test_settings_history_limit_change_removes_extra_items_without_rebuilding(
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(
        [
            _history_entry("first"),
            _history_entry("second"),
            _history_entry("third"),
        ]
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    newest_item = dialog.history_list.item(0)

    dialog.history_max_spin.setValue(2)

    assert dialog.history_list.count() == 2
    assert dialog.history_list.item(0) is newest_item
    _ = app


def test_settings_history_multiselect_copy_joins_selected_entries(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(
        [
            _history_entry("first"),
            _history_entry("second"),
            _history_entry("third"),
        ]
    )
    clipboard = _FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()

    dialog.history_list.item(0).setSelected(True)
    dialog.history_list.item(1).setSelected(True)
    dialog._copy_selected_history()

    assert clipboard.text() == "second\n\nthird"
    assert dialog.history_edit_button.isEnabled() is False
    assert dialog.history_delete_button.isEnabled() is True
    _ = app


def test_settings_history_multiselect_delete_removes_selected_entries(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(
        [
            _history_entry("first"),
            _history_entry("second"),
            _history_entry("third"),
        ]
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    first_item = dialog.history_list.item(2)

    dialog.history_list.item(0).setSelected(True)
    dialog.history_list.item(1).setSelected(True)
    dialog._delete_selected_history()

    assert [entry.text for entry in history_store.load()] == ["first"]
    assert dialog.history_list.count() == 1
    assert dialog.history_list.item(0) is first_item
    _ = app


def test_settings_history_edit_updates_item_without_rebuilding_others(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(
        [
            _history_entry("first"),
            _history_entry("second"),
        ]
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: "second edited",
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    first_item = dialog.history_list.item(1)

    dialog.history_list.item(0).setSelected(True)
    dialog._edit_selected_history()

    assert "second edited" in dialog.history_list.item(0).text()
    assert dialog.history_list.item(0).isSelected() is True
    assert dialog.history_detail.toPlainText() == "second edited"
    assert dialog.history_list.item(1) is first_item
    _ = app


def _history_tab_dialog(tmp_path, entries):
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(entries)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog.tabs.setCurrentIndex(dialog.tabs.indexOf(dialog._history_tab))
    dialog.show()
    dialog._refresh_history_list()
    QtWidgets.QApplication.processEvents()
    return dialog


def test_settings_history_row_shortens_a_long_model_id_and_keeps_it_in_the_tooltip(
    tmp_path,
):
    long_id = "mistralai/voxtral-small-24b-2507-instruct-chat-template-q4_k_m"
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _history_tab_dialog(
        tmp_path,
        [
            TranscriptHistoryEntry.new(
                text="hallo welt", engine="custom", model=long_id, mode="batch"
            )
        ],
    )

    item = dialog.history_list.item(0)

    assert long_id not in item.text()
    assert item.text().endswith("| hallo welt")
    assert item.toolTip() == f"Custom endpoint / {long_id}"
    # An edit rebuilds the row's text in place: the tooltip must follow it.
    dialog._history_store.save(
        [
            TranscriptHistoryEntry.new(
                text="hallo welt", engine="groq", model="whisper-large-v3", mode="batch"
            )
        ]
    )
    dialog._refresh_history_list(force=True)
    assert dialog.history_list.item(0).toolTip() == "Groq / whisper-large-v3"


def test_settings_history_refresh_keeps_the_detail_pane_where_it_was_scrolled(
    tmp_path,
):
    text = "\n".join(f"line {number}" for number in range(400))
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _history_tab_dialog(
        tmp_path,
        [
            TranscriptHistoryEntry.new(
                text=text, engine="local", model="small", mode="batch"
            )
        ],
    )
    dialog.history_list.item(0).setSelected(True)
    QtWidgets.QApplication.processEvents()
    bar = dialog.history_detail.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    scrolled = bar.value()

    dialog._refresh_history_list(force=True)
    QtWidgets.QApplication.processEvents()

    assert dialog.history_detail.toPlainText() == text
    assert bar.value() == scrolled


def _scrolled_halfway_in_the_tab(dialog):
    dialog.history_list.item(0).setSelected(True)
    QtWidgets.QApplication.processEvents()
    bar = dialog.history_detail.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    return bar, bar.value()


def test_settings_history_edit_keeps_the_detail_scroll_position(monkeypatch, tmp_path):
    """The pane decides by the entry, not by its text: editing the shown entry
    used to send the reader back to the top."""
    text = "\n".join(f"line {number}" for number in range(400))
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _history_tab_dialog(
        tmp_path,
        [
            TranscriptHistoryEntry.new(
                text=text, engine="local", model="small", mode="batch"
            )
        ],
    )
    bar, scrolled = _scrolled_halfway_in_the_tab(dialog)
    monkeypatch.setattr(
        "stt_app.settings_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: text.replace("line 3\n", "line three\n"),
    )

    dialog._edit_selected_history()
    QtWidgets.QApplication.processEvents()

    assert "line three" in dialog.history_detail.toPlainText()
    assert bar.value() == scrolled


def test_settings_history_another_entry_with_the_same_text_starts_at_the_top(tmp_path):
    text = "\n".join(f"line {number}" for number in range(400))
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    entry = TranscriptHistoryEntry.new(
        text=text, engine="local", model="small", mode="batch"
    )
    dialog = _history_tab_dialog(tmp_path, [entry, entry])
    bar, _scrolled = _scrolled_halfway_in_the_tab(dialog)

    # One selection change, as a click does: a separate `clearSelection` would
    # empty the pane first and hide the defect.
    dialog.history_list.setCurrentRow(1)
    QtWidgets.QApplication.processEvents()

    assert dialog.history_list.item(1).isSelected()
    assert not dialog.history_list.item(0).isSelected()
    assert dialog.history_detail.toPlainText() == text
    assert bar.value() == 0


def test_settings_history_edit_tells_the_controller(monkeypatch, tmp_path):
    """A result that was not inserted pastes the edited text, which the
    controller only knows when the editor tells it (owner's rule 2026-10-09)."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("first")])
    monkeypatch.setattr(
        "stt_app.settings_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: "first edited",
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    edits = []

    class _Listener:
        def on_history_entry_edited(self, original, updated):
            edits.append((original.text, updated.text))

    dialog._controller = _Listener()
    dialog._history_store = history_store
    dialog._refresh_history_list()
    dialog.history_list.item(0).setSelected(True)

    dialog._edit_selected_history()

    assert edits == [("first", "first edited")]
    _ = app


def test_settings_history_edit_reports_a_store_it_cannot_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """The refusal reaches the tab's own status label, not a popup.

    `update_entry_text` raises `StoreUnavailableError` rather than writing the
    empty default over the transcripts. Unguarded that escapes into the Qt
    slot, where the traceback goes to a stderr a windowed build does not have:
    the Edit button simply does nothing.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("first")])
    monkeypatch.setattr(
        "stt_app.settings_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: "first edited",
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    dialog.history_list.item(0).setSelected(True)

    with files_no_read_gets_past(history_store.path, backup_path(history_store.path)):
        dialog._edit_selected_history()

    status = dialog.history_status_label.text()
    assert "could not be read" in status
    assert "history.json" in status
    assert [entry.text for entry in history_store.load()] == ["first"]
    _ = app


def test_settings_history_delete_reports_a_store_it_cannot_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """Same road through Delete selected, and the entries are still there."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("first"), _history_entry("second")])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    dialog.history_list.item(0).setSelected(True)

    with files_no_read_gets_past(history_store.path, backup_path(history_store.path)):
        dialog._delete_selected_history()

    status = dialog.history_status_label.text()
    assert "could not be read" in status
    assert "history.json" in status
    assert history_store.count() == 2
    _ = app


def test_history_retranscribe_prepares_retained_audio_on_import_tab(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "retained.wav"
    audio.write_bytes(b"RIFF retained audio")
    entry = TranscriptHistoryEntry.new(
        text="original transcript",
        engine="local",
        model="large-v3",
        mode="batch",
        source_audio_path=str(audio),
    )
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([entry])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    dialog.history_list.item(0).setSelected(True)

    assert dialog.history_retranscribe_button.isEnabled() is True
    assert dialog.history_show_audio_button.isEnabled() is True

    dialog._prepare_selected_history_retranscription()

    assert dialog.tabs.currentWidget() is dialog._import_tab
    assert dialog._selected_import_file_path == str(audio)
    assert dialog.import_engine_combo.currentData() == "local"
    assert dialog.import_model_combo.currentData() == "large-v3"
    assert "separate entry" in dialog.import_result_label.text()
    _ = app


def test_settings_history_search_reloads_and_retranscribes_the_filtered_entry(
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    recordings = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    recording = recordings.save_recording(
        b"RIFF retained audio", keep_after_success=True
    )
    assert recordings.mark_completed(expected_recording_id=recording.recording_id)
    target = TranscriptHistoryEntry.new(
        text="Beginning of the transcript. " * 180 + "Nur im Volltext",
        engine="local",
        model="large-v3",
        mode="batch",
        source_recording_id=recording.recording_id,
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    history.save([target, _history_entry("An unrelated dictation")])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(history_max_items=1)),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        last_recording_store=recordings,
    )
    dialog._history_store = history
    dialog.tabs.setCurrentWidget(dialog._history_tab)
    dialog._refresh_history_list()
    assert dialog.history_list.count() == 1

    dialog.history_search_edit.setText("nur IM volltext")
    assert not dialog.has_unsaved_changes()
    item = dialog.history_list.item(0)
    assert dialog.history_list.count() == 1
    assert "Volltext" not in item.text()
    dialog.history_list.setCurrentItem(item)
    assert dialog.history_detail.toPlainText() == target.text

    history.add_entry(_history_entry("auch nur im Volltext"), max_items=0)
    dialog._refresh_history_list(force=True)
    assert dialog.history_list.count() == 2
    assert dialog.history_list.currentItem() is item
    assert dialog.history_list.selectedItems() == [item]
    assert dialog.history_search_edit.text() == "nur IM volltext"
    assert dialog.history_count_label.text() == "2 matches · 3 stored entries"

    dialog.history_retranscribe_button.click()
    assert dialog.tabs.currentWidget() is dialog._import_tab
    assert dialog._selected_import_file_path == str(recordings.audio_path)
    assert dialog._selected_import_recording_id == recording.recording_id
    _ = app


def test_import_keeps_its_file_when_history_or_the_chooser_selects_another(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    first = tmp_path / "first.wav"
    second = tmp_path / "second.wav"
    first.write_bytes(b"RIFF first")
    second.write_bytes(b"RIFF second")
    history = TranscriptHistoryStore(path=tmp_path / "history.json")
    history.save(
        [
            TranscriptHistoryEntry.new(
                text="Previous transcript",
                engine="local",
                model="large-v3",
                mode="batch",
                source_audio_path=str(second),
            )
        ]
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    try:
        dialog.show()
        dialog._history_store = history
        dialog._refresh_history_list()
        dialog.history_list.item(0).setSelected(True)
        dialog._set_selected_import_file(str(first))
        dialog._choose_import_file()
        chooser = dialog._import_file_dialog
        assert chooser is not None
        monkeypatch.setattr(
            settings_dialog_module.threading.Thread, "start", lambda _: None
        )

        dialog._transcribe_selected_import_file()
        chooser.fileSelected.emit(str(second))
        chooser_was_closed = not chooser.isVisible()
        dialog.tabs.setCurrentWidget(dialog._history_tab)
        dialog.history_list.item(0).setSelected(True)
        dialog._prepare_selected_history_retranscription()

        assert dialog._selected_import_file_path == str(first)
        assert dialog.tabs.currentWidget() is dialog._history_tab
        assert "current import" in dialog.history_status_label.text()
        assert chooser_was_closed
        dialog._finish_import_transcription(True, "First transcript")
        assert not dialog.history_status_label.text()
        assert dialog.import_result_text.toPlainText() == "First transcript"
        assert dialog._selected_import_file_path == str(first)
        dialog._prepare_selected_history_retranscription()
        assert dialog._selected_import_file_path == str(second)
    finally:
        dialog.close()
        app.processEvents()


def test_closing_settings_dismisses_the_non_modal_audio_chooser():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    dialog._choose_import_file()
    chooser = dialog._import_file_dialog
    assert chooser is not None and chooser.isVisible()

    dialog.reject()

    try:
        assert dialog._import_file_dialog is None
        assert not chooser.isVisible()
    finally:
        chooser.close()
        app.processEvents()


def test_history_show_audio_selects_file_in_explorer(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "retained.wav"
    audio.write_bytes(b"RIFF retained audio")
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(
        [
            TranscriptHistoryEntry.new(
                text="transcript",
                engine="local",
                model="large-v3",
                mode="batch",
                source_audio_path=str(audio),
            )
        ]
    )
    starts: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(
        QtCore.QProcess,
        "startDetached",
        lambda program, args: starts.append((program, args)) or True,
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    dialog.history_list.item(0).setSelected(True)

    dialog._show_selected_history_audio_file()

    assert starts[0][0] == "explorer.exe"
    assert starts[0][1][0].startswith("/select,")
    assert "retained.wav" in starts[0][1][0]
    _ = app


def test_settings_history_tab_has_export_import_clear_buttons_and_count_label(
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("alpha"), _history_entry("beta")])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(history_max_items=1)),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()

    assert dialog.history_export_button.text() == "Export..."
    assert dialog.history_import_button.text() == "Import..."
    assert dialog.history_clear_button.text() == "Clear history"
    assert dialog.history_count_label.text() == (
        "2 entries stored (limit 1); showing only the latest"
    )
    _ = app


def test_settings_history_export_writes_file(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("alpha"), _history_entry("beta")])
    export_path = tmp_path / "export.json"
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(export_path), "JSON files (*.json)"),
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store

    dialog._export_history()

    assert export_path.exists()
    exported = json.loads(export_path.read_text(encoding="utf-8"))
    assert len(exported) == 2
    assert "Exported 2 entries" in dialog.history_status_label.text()
    _ = app


def test_settings_history_clear_empties_store_after_confirmation(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("alpha"), _history_entry("beta")])
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()

    dialog._clear_history()

    assert history_store.count() == 0
    assert dialog.history_list.count() == 0
    assert "History cleared" in dialog.history_status_label.text()
    _ = app


def test_settings_history_import_appends_entries(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("old")])
    import_file = tmp_path / "import.json"
    import_file.write_text(
        json.dumps(
            [
                {
                    # Dated *after* the stored entry, which `_history_entry`
                    # stamps with `datetime.now`. It read 2026-03-03 before --
                    # five months earlier than the entry it is named newer
                    # than -- so the assertion below pinned position rather
                    # than time, which is the confusion that let an import
                    # push real dictations out of the store.
                    "created_at": "2099-03-03T00:00:00+00:00",
                    "text": "new-1",
                    "engine": "local",
                    "model": "large-v3",
                    "mode": "batch",
                },
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(import_file), "JSON files (*.json)"),
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(history_max_items=20)),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()

    dialog._import_history()

    assert history_store.count() == 2
    assert [entry.text for entry in history_store.load()] == ["old", "new-1"]
    assert [entry.text for entry in history_store.recent_entries(2)] == [
        "new-1",
        "old",
    ]
    assert "Imported 1 entry" in dialog.history_status_label.text()
    _ = app


@pytest.mark.parametrize(("committed_limit", "expected_imported"), [(2, 1), (4, 2)])
def test_settings_history_import_rechecks_the_committed_limit_after_confirmation(
    monkeypatch, tmp_path, committed_limit, expected_imported
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    history_store.add_entry(_history_entry("old"), max_items=3)
    import_store = TranscriptHistoryStore(tmp_path / "import.json")
    import_store.save(
        [
            TranscriptHistoryEntry(
                f"2099-01-0{day}T00:00:00+00:00",
                f"incoming-{day}",
                "local",
                "large-v3",
                "batch",
            )
            for day in (3, 1, 2)
        ]
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *_args: (str(import_store.path), "JSON files (*.json)"),
    )
    store = _FakeSettingsStore(AppSettings(history_max_items=3))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog.history_max_spin.setValue(0)
    prompts = []

    def confirm(*, import_count, free_slots, max_items):
        prompts.append((import_count, free_slots, max_items))
        store.save(dataclasses.replace(store.load(), history_max_items=committed_limit))
        return "free"

    monkeypatch.setattr(dialog, "_prompt_history_import_overflow", confirm)

    dialog._import_history()

    assert prompts == [(3, 2, 3)]
    expected = ["old", "incoming-3"]
    if expected_imported == 2:
        expected.insert(1, "incoming-2")
    assert [entry.text for entry in history_store.load()] == expected
    feedback = dialog.history_status_label.text()
    assert (
        "Imported 1 of 2" if expected_imported == 1 else "Imported 2 entries"
    ) in feedback
    assert store.load().history_max_items == committed_limit
    assert dialog.history_max_spin.value() == 0
    dialog.deleteLater()
    _ = app


def test_settings_history_import_overflow_switches_to_unlimited(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("old-1"), _history_entry("old-2")])
    import_file = tmp_path / "import.json"
    import_file.write_text(
        json.dumps(
            [
                {
                    "created_at": "2026-03-03T00:00:00+00:00",
                    "text": "new-1",
                    "engine": "local",
                    "model": "large-v3",
                    "mode": "batch",
                },
                {
                    "created_at": "2026-03-03T00:00:01+00:00",
                    "text": "new-2",
                    "engine": "local",
                    "model": "large-v3",
                    "mode": "batch",
                },
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(import_file), "JSON files (*.json)"),
    )

    store = _FakeSettingsStore(AppSettings(history_max_items=2))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list()
    dialog._prompt_history_import_overflow = lambda **_kwargs: "unlimited"

    dialog._import_history()

    assert dialog.history_max_spin.value() == 0
    assert store.saved is not None
    assert store.saved.history_max_items == 0
    assert dialog._loaded_settings.history_max_items == 0
    assert history_store.count() == 4
    assert "Imported 2 entries" in dialog.history_status_label.text()

    # A later Save must not treat the already-persisted limit as a pending change
    # (no "Reduce history size" confirmation would be answered in this test).
    dialog._save()
    assert store.saved.history_max_items == 0
    _ = app


def test_language_options_follow_the_selected_local_model():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(
            engine="local",
            model_size="granite-speech-5.0-2b",
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert _combo_data(dialog.language_combo) == [
        "auto",
        "de",
        "en",
        "fr",
        "es",
        "pt",
        "ja",
    ]

    # Parakeet accepts no language at all, so the picker must collapse to Auto.
    parakeet_index = dialog.model_combo.findData("parakeet-tdt-0.6b-v3")
    assert parakeet_index >= 0
    dialog.model_combo.setCurrentIndex(parakeet_index)

    assert _combo_data(dialog.language_combo) == ["auto"]

    # Cohere is the mirror image: every language except Auto.
    cohere_index = dialog.model_combo.findData("cohere-transcribe-03-2026")
    assert cohere_index >= 0
    dialog.model_combo.setCurrentIndex(cohere_index)

    assert _combo_offers(dialog.language_combo, "auto") is False
    assert _combo_item_enabled(dialog.language_combo, "de") is True

    for model in ("cohere-transcribe-2.0-nano", "cohere-transcribe-2.0"):
        index = dialog.model_combo.findData(model)
        assert index >= 0
        dialog.model_combo.setCurrentIndex(index)
        assert set(_combo_data(dialog.language_combo)) == {
            "auto",
            "ar",
            "de",
            "el",
            "en",
            "es",
            "fr",
            "it",
            "ja",
            "ko",
            "nl",
            "pl",
            "pt",
            "vi",
            "zh",
        }
    _ = app


def test_cohere_v2_explains_auto_when_the_saved_language_is_unavailable():
    store = _FakeSettingsStore(
        AppSettings(engine="local", model_size="large-v3", language_mode="ru")
    )
    dialog = _dialog_for(store.load(), store)
    try:
        index = dialog.model_combo.findData("cohere-transcribe-2.0-nano")
        assert index >= 0
        dialog.model_combo.setCurrentIndex(index)

        assert dialog.language_combo.currentData() == "auto"
        assert dialog._language_mode_selected() == "ru"
        assert "Auto is used here." in dialog.language_note_label.text()
        assert "Russian stays saved" in dialog.language_note_label.text()
    finally:
        dialog.close()
        dialog.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def test_deepgram_language_options_follow_selected_model():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(engine="speechmatics", speechmatics_model="melia-1")
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert _combo_item_enabled(dialog.language_combo, "auto") is True
    enhanced_index = dialog.remote_model_combo.findData("enhanced")
    dialog.remote_model_combo.setCurrentIndex(enhanced_index)

    # Only Melia 1 has Auto; Enhanced needs a chosen language.
    assert _combo_offers(dialog.language_combo, "auto") is False
    assert _combo_item_enabled(dialog.language_combo, "fr") is True
    _ = app


def test_combo_popups_use_single_pass_uniform_list_views():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    view = dialog.engine_combo.view()
    assert isinstance(view, QtWidgets.QListView)
    assert view.layoutMode() == QtWidgets.QListView.SinglePass
    assert view.spacing() == 0
    _ = app


def test_settings_dialog_precomputes_size_before_first_show():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog._initial_dialog_size_applied is True
    assert dialog.size() == dialog._default_dialog_size
    _ = app


def test_settings_dialog_uses_roomier_default_size_when_screen_allows(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(
        SettingsDialog,
        "_available_dialog_size",
        lambda _self: QtCore.QSize(2000, 2000),
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.size().width() >= 780
    assert dialog.size().height() >= 960
    _ = app


@pytest.mark.pixel_exact
def test_settings_dialog_size_stays_stable_when_switching_tabs(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(
        SettingsDialog,
        "_available_dialog_size",
        lambda _self: QtCore.QSize(2000, 2000),
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    initial_size = QtCore.QSize(dialog.size())
    for index in range(dialog.tabs.count()):
        dialog.tabs.setCurrentIndex(index)
        app.processEvents()
        assert dialog.size() == initial_size
    _ = app


def test_settings_tab_widths_stay_stable_when_selection_changes():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    tab_bar = dialog.tabs.tabBar()
    initial_widths = [
        tab_bar.tabRect(index).width() for index in range(dialog.tabs.count())
    ]
    for index in range(dialog.tabs.count()):
        dialog.tabs.setCurrentIndex(index)
        app.processEvents()
        assert [
            tab_bar.tabRect(inner_index).width()
            for inner_index in range(dialog.tabs.count())
        ] == initial_widths
    _ = app


def test_the_three_form_tabs_share_label_column_width():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    general_tab = dialog.tabs.widget(0)
    hotkeys_tab = dialog.tabs.widget(1)
    audio_tab = dialog.tabs.widget(2)
    labels_by_text = {
        label.text(): label
        for tab in (general_tab, hotkeys_tab, audio_tab)
        for label in tab.findChildren(QtWidgets.QLabel)
    }
    labels = [
        labels_by_text["Recording Hotkey"],
        labels_by_text["Engine"],
        labels_by_text["Paste Mode"],
        labels_by_text["Auto-Stop Level"],
        labels_by_text["Recordings Folder"],
        labels_by_text["Overlay Corner"],
    ]

    widths = {label.minimumWidth() for label in labels}
    assert len(widths) == 1
    assert next(iter(widths)) > 0
    _ = app


def test_remote_provider_key_fields_align_with_azure_endpoint():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    remote_index = next(
        index
        for index in range(dialog.tabs.count())
        if dialog.tabs.tabText(index) == "Providers"
    )
    dialog.tabs.setCurrentIndex(remote_index)
    dialog.show()
    app.processEvents()

    key_x = dialog.assemblyai_key_edit.mapTo(dialog, QtCore.QPoint(0, 0)).x()
    endpoint_x = dialog.azure_endpoint_edit.mapTo(dialog, QtCore.QPoint(0, 0)).x()
    assert abs(key_x - endpoint_x) <= 2
    # The custom endpoint's group uses the same columns, so its key field and
    # its row buttons line up with the cloud providers' above it. (OpenAI has
    # no region picker, so its key field spans the whole key column; a
    # provider with one shares the column with it.)
    for cloud, custom in (
        (dialog._provider_key_edits["openai"], dialog.custom_key_edit),
        (
            dialog._provider_test_buttons["assemblyai"],
            dialog._provider_test_buttons["custom"],
        ),
        (
            dialog._provider_status_labels["assemblyai"],
            dialog._provider_status_labels["custom"],
        ),
    ):
        left = cloud.mapTo(dialog, QtCore.QPoint(0, 0)).x()
        assert left == custom.mapTo(dialog, QtCore.QPoint(0, 0)).x()
        assert cloud.width() == custom.width()
    _ = app


def test_remote_provider_labels_align_with_key_field_center():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    remote_index = next(
        index
        for index in range(dialog.tabs.count())
        if dialog.tabs.tabText(index) == "Providers"
    )
    dialog.tabs.setCurrentIndex(remote_index)
    dialog.show()
    app.processEvents()

    provider_label = next(
        label
        for label in dialog.findChildren(QtWidgets.QLabel)
        if label.text() == "AssemblyAI"
    )
    provider_center = provider_label.mapTo(dialog, provider_label.rect().center()).y()
    key_center = dialog.assemblyai_key_edit.mapTo(
        dialog,
        dialog.assemblyai_key_edit.rect().center(),
    ).y()
    assert abs(provider_center - key_center) <= 2
    _ = app


def test_remote_provider_status_badges_use_calculated_fixed_width():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    expected_width = dialog._provider_status_badge_width()
    longest_status = max(
        settings_dialog_module._PROVIDER_STATUS_BADGE_TEXTS,
        key=dialog.fontMetrics().horizontalAdvance,
    )
    assert longest_status == "Will clear on Save"
    assert expected_width == (
        dialog.fontMetrics().horizontalAdvance(longest_status)
        + settings_dialog_module._PROVIDER_STATUS_BADGE_HORIZONTAL_PADDING_PX
    )
    for badge in dialog._provider_status_labels.values():
        assert badge.minimumWidth() == expected_width
        assert badge.maximumWidth() == expected_width
    _ = app


def test_delete_selected_cached_model_updates_feedback(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    calls = {"delete": 0}

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.delete_cached_model",
        lambda _model_name, _model_dir="", **_kwargs: (
            calls.__setitem__("delete", calls["delete"] + 1) or 1
        ),
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    # Prepare a verified row through the immediate scan fake. The deferred
    # tab scan has its own test, and is not part of the Delete action.
    dialog._refresh_local_model_views(force=True)
    _wait_for_the_deferred_local_refresh(dialog)
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _select_local_model_names(dialog, "large-v3")

    dialog._delete_selected_cached_model()

    assert calls["delete"] == 1
    assert "Deleted large-v3" in dialog.local_models_action_label.text()
    _ = app


def _models_tab_with_a_retired_model_on_disk(
    monkeypatch, deleted=None, retired="granite-speech-4.1-2b"
):
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3", retired],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.delete_cached_model",
        lambda name, _model_dir="", **_kwargs: (
            (deleted.append(name) if deleted is not None else 0) or 1
        ),
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )
    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _ImmediateThread)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, "large-v3", retired, cached=True)
    return dialog


# Granite 4.1 (an ONNX folder) and distil-large-v3.5 (a Whisper size in the
# Hugging Face cache, retired 2026-12-08), each by the name its row shows.
_RETIRED_ROWS = [
    ("granite-speech-4.1-2b", "IBM Granite Speech 4.1 2B"),
    ("distil-large-v3.5", "distil-large-v3.5"),
]


@pytest.mark.parametrize(("retired", "name"), _RETIRED_ROWS)
def test_a_retired_model_on_disk_is_a_row_marked_no_longer_offered(
    monkeypatch, retired, name
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _models_tab_with_a_retired_model_on_disk(monkeypatch, retired=retired)

    rows = {
        str(dialog.local_models_list.item(i).data(QtCore.Qt.UserRole)): (
            dialog.local_models_list.item(i).text()
        )
        for i in range(dialog.local_models_list.count())
    }
    assert "No longer offered" in rows[retired]
    assert name in rows[retired]
    assert "removed" not in rows[retired]
    # Listed after the offered models, which keep their own state.
    assert list(rows)[-1] == retired
    assert "Downloaded" in rows["large-v3"]
    # It is not counted as one of the offered models, and no picker offers it.
    assert "Downloaded (1 of" in dialog.local_models_label.text()
    assert dialog.model_combo.findData(retired) == -1
    dialog.deleteLater()
    _ = app


@pytest.mark.parametrize(("retired", "_name"), _RETIRED_ROWS)
def test_a_retired_model_row_can_only_be_deleted(monkeypatch, retired, _name):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    deleted: list[str] = []
    dialog = _models_tab_with_a_retired_model_on_disk(
        monkeypatch, deleted, retired=retired
    )

    _select_local_model_names(dialog, retired)
    dialog._update_local_model_actions()

    assert dialog.delete_selected_model_button.isEnabled()
    assert not dialog.download_selected_models_button.isEnabled()
    # Never downloaded, whatever is asked for.
    assert dialog._missing_downloadable_models([retired]) == []
    assert retired not in dialog._missing_downloadable_models()

    dialog._delete_selected_cached_model()

    assert deleted == [retired]
    dialog.deleteLater()
    _ = app


def test_download_all_missing_never_counts_a_retired_model(monkeypatch):
    """With every offered model on disk the button has nothing to do, although a
    retired model sits in the list."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": [*VALID_MODEL_SIZES, "tiny"],
    )
    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _ImmediateThread)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, "tiny", cached=True)

    assert not dialog.download_all_missing_models_button.isEnabled()
    assert dialog._missing_downloadable_models() == []
    dialog.deleteLater()
    _ = app


def _retired_row_names(dialog) -> list[str]:
    from stt_app.config import RETIRED_LOCAL_MODEL_REPOS

    return [
        str(dialog.local_models_list.item(i).data(QtCore.Qt.UserRole))
        for i in range(dialog.local_models_list.count())
        if str(dialog.local_models_list.item(i).data(QtCore.Qt.UserRole))
        in RETIRED_LOCAL_MODEL_REPOS
    ]


def test_retired_rows_go_while_the_inventory_is_unverified(monkeypatch, tmp_path):
    """A changed Model Dir, a pending scan: the rows of the old folder are not
    the new folder's, and Delete on them would act on nothing the user sees."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _models_tab_with_a_retired_model_on_disk(monkeypatch)
    assert _retired_row_names(dialog) == ["granite-speech-4.1-2b"]

    held: list = []

    class _Held:
        def __init__(self, target, name=None, daemon=None):
            held.append(target)

        def start(self):
            pass

    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _Held)
    other = tmp_path / "another-model-dir"
    other.mkdir()
    dialog.model_dir_edit.setText(str(other))
    dialog._refresh_local_model_views()

    assert held, "the scan was not requested"
    assert _retired_row_names(dialog) == []
    _select_local_model_names(dialog, "granite-speech-4.1-2b")
    dialog._update_local_model_actions()
    assert not dialog.delete_selected_model_button.isEnabled()
    dialog.deleteLater()
    _ = app


def _delete_confirmation(monkeypatch, tmp_path, scanned, select, *, in_default=()):
    """Run Delete Selected for `select` over real folders and return the
    confirmation text and the result line."""
    from stt_app.transcriber import local_faster_whisper

    default = tmp_path / "shared-default-cache"
    default.mkdir()
    model_dir = tmp_path / "own-model-dir"
    model_dir.mkdir()
    for folder in in_default:
        (default / folder).mkdir()
    monkeypatch.setattr(
        local_faster_whisper, "default_hf_cache_dir", lambda: str(default)
    )
    asked: list[str] = []
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models", lambda _dir="": list(scanned)
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.delete_cached_model",
        lambda _name, _dir="", **_kwargs: 1,
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda parent, title, text, *a, **k: (
            asked.append(text),
            QtWidgets.QMessageBox.Yes,
        )[1],
    )
    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _ImmediateThread)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(model_dir=str(model_dir))),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, *select, cached=True)
    _select_local_model_names(dialog, *select)
    dialog._delete_selected_cached_model()
    result = dialog.local_models_action_label.text()
    dialog.deleteLater()
    return asked[0], result, model_dir


def test_the_delete_dialog_and_result_name_models_as_the_rows_do(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    asked, result, _ = _delete_confirmation(
        monkeypatch,
        tmp_path,
        ["granite-speech-5.0-2b", "granite-speech-4.1-2b"],
        ["granite-speech-4.1-2b", "granite-speech-5.0-2b"],
    )

    for text in (asked, result):
        assert "IBM Granite Speech 4.1 2B" in text
        assert "IBM Granite Speech 5.0 2B" in text
        assert "granite-speech-4.1-2b" not in text
        assert "granite-speech-5.0-2b" not in text
    assert result.startswith("Deleted ")
    _ = app


def test_a_folder_in_the_shared_huggingface_cache_is_called_shared(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    asked, _result, _ = _delete_confirmation(
        monkeypatch,
        tmp_path,
        ["large-v3", "tiny"],
        ["tiny"],
        in_default=["models--Systran--faster-whisper-tiny"],
    )

    assert "Other programs that use the Hugging Face cache share these files" in asked
    assert "download them again" in asked
    assert "Recorder" not in asked
    _ = app


def test_a_folder_in_the_users_own_model_dir_is_not_called_shared(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from stt_app.transcriber import local_faster_whisper

    own = tmp_path / "own-model-dir"
    (own / "models--Systran--faster-whisper-tiny").mkdir(parents=True)
    monkeypatch.setattr(
        local_faster_whisper, "default_hf_cache_dir", lambda: str(tmp_path / "empty")
    )
    asked: list[str] = []
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models", lambda _dir="": ["tiny"]
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.delete_cached_model", lambda _n, _d="": 1
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda parent, title, text, *a, **k: (
            asked.append(text),
            QtWidgets.QMessageBox.No,
        )[1],
    )
    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _ImmediateThread)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(model_dir=str(own))),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, "tiny", cached=True)
    _select_local_model_names(dialog, "tiny")

    dialog._delete_selected_cached_model()

    assert asked and "Other programs" not in asked[0]
    assert str(own / "models--Systran--faster-whisper-tiny") in asked[0]
    dialog.deleteLater()
    _ = app


def test_a_long_path_in_the_models_status_line_wraps_inside_the_group(monkeypatch):
    """At the default width an error naming a path (no spaces) was clipped at
    the group's right edge. It wraps at the path's backslashes, the tooltip and
    `text()` keep the text as written, and Copy gives it back without the
    invisible break characters."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _models_tab_with_a_retired_model_on_disk(monkeypatch)
    dialog.resize(860, 960)
    dialog.show()
    app.processEvents()
    path = "C:\\Users\\someone\\AppData\\Local\\Temp\\" + "\\".join(
        f"a_rather_long_folder_name_{i}" for i in range(8)
    )
    message = f"Failed to delete: 'tiny': [WinError 5] Access is denied: '{path}'"
    label = dialog.local_models_action_label

    label.setText(message)
    app.processEvents()

    painted = QtWidgets.QLabel.text(label)
    needed = label.fontMetrics().boundingRect(
        QtCore.QRect(0, 0, label.width(), 100000), QtCore.Qt.TextWordWrap, painted
    )
    assert label.width() > 100
    assert needed.width() <= label.width(), (needed.width(), label.width())
    assert label.text() == message
    assert label.toolTip() == message
    copied: list[str] = []
    monkeypatch.setattr(
        "stt_app.settings_dialog_helpers.copy_text",
        lambda text: copied.append(text) or True,
    )
    label.copy_message()
    assert copied == [message]
    dialog.deleteLater()
    _ = app


def test_local_tab_can_download_selected_model(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    cached: list[str] = []

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": list(cached),
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.start_model_download_process",
        lambda model_name, _model_dir="": (
            cached.append(model_name) or _CompletedDownloadProcess()
        ),
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, "large-v3-turbo")

    _select_local_model_names(dialog, "large-v3-turbo")

    dialog._download_selected_local_models()

    assert "Downloaded: large-v3-turbo" in dialog.local_models_action_label.text()
    _wait_for_the_deferred_local_refresh(dialog)
    assert "large-v3-turbo" in dialog.local_models_label.text()
    _ = app


def test_local_tab_names_the_modelscope_host_that_served_a_download(monkeypatch):
    """Hugging Face failed and modelscope.ai served the files: the finished
    line says so, so a blocked network is visible, not silent."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    cached: list[str] = []
    state = local_model_download._ProgressState()
    state.set_mirror_host("modelscope.ai")

    def _start(model_name, _model_dir=""):
        cached.append(model_name)
        process = _CompletedDownloadProcess()
        process._stt_progress = state
        return process

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": list(cached),
    )
    monkeypatch.setattr("stt_app.settings_dialog.start_model_download_process", _start)
    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _ImmediateThread)

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, "large-v3-turbo")
    _select_local_model_names(dialog, "large-v3-turbo")

    dialog._download_selected_local_models()

    assert (
        "Downloaded: large-v3-turbo (from modelscope.ai)"
        in dialog.local_models_action_label.text()
    )
    _ = app


def test_local_tab_keeps_all_source_reasons_in_the_tooltip_and_log(monkeypatch, caplog):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    message = (
        "Hugging Face: metadata request failed.\n"
        "modelscope.cn: no matching files. modelscope.ai: timed out."
    )
    process = _CompletedDownloadProcess()
    process.returncode = 1
    process._stt_error_log = io.StringIO(
        local_model_download.DOWNLOAD_ERROR_PREFIX + json.dumps(message) + "\n"
    )
    monkeypatch.setattr(
        settings_dialog_module, "start_model_download_process", lambda *_: process
    )
    monkeypatch.setattr(settings_dialog_module.threading, "Thread", _ImmediateThread)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._start_local_model_download(["large-v3"])
    app.processEvents()

    text = " ".join(message.splitlines())
    assert text in dialog.local_models_action_label.toolTip()
    assert text in caplog.text
    dialog.close()


def test_local_tab_queues_another_download_while_one_is_active(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    first_started = threading.Event()
    release_first = threading.Event()
    calls: list[str] = []

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": list(calls),
    )

    def _start_download(model_name: str, _model_dir: str = ""):
        calls.append(model_name)
        if model_name == "large-v3-turbo":
            first_started.set()
            return _BlockingDownloadProcess(release_first)
        return _CompletedDownloadProcess()

    monkeypatch.setattr(
        "stt_app.settings_dialog.start_model_download_process",
        _start_download,
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)

    dialog._start_local_model_download(["large-v3-turbo"])
    worker = dialog._active_local_model_download_thread
    assert worker is not None
    try:
        assert first_started.wait(timeout=15.0)
        app.processEvents()

        _select_local_model_names(dialog, "large-v3")
        assert dialog.download_selected_models_button.isEnabled() is True
        assert dialog.model_dir_edit.isEnabled() is False

        dialog._download_selected_local_models()
        dialog._start_local_model_download(["large-v3"])

        active, queued, running = dialog._local_model_download_snapshot()
        assert active is not None and active[0] == "large-v3-turbo"
        assert [name for name, _model_dir in queued] == ["large-v3"]
        assert running is True
    finally:
        release_first.set()
        worker.join(timeout=15.0)
    assert not worker.is_alive()
    _wait_for_qt(
        lambda: dialog._active_local_model_download_thread is None,
        "Download completion did not reach the Models tab.",
    )
    assert calls == ["large-v3-turbo", "large-v3"]
    assert (
        "Downloaded: large-v3-turbo, large-v3"
        in dialog.local_models_action_label.text()
    )
    _ = app


def test_local_tab_can_cancel_active_and_queued_downloads(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    started = threading.Event()
    release = threading.Event()
    waits = []

    class Process(_BlockingDownloadProcess):
        def wait(self, timeout=None):
            waits.append(threading.current_thread())
            return super().wait(timeout)

    process = Process(release)

    monkeypatch.setattr(
        "stt_app.settings_dialog.start_model_download_process",
        lambda _model_name, _model_dir="": started.set() or process,
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.cleanup_incomplete_model_download",
        lambda _model_name, _model_dir="": (1, 2_000_000, 0),
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._start_local_model_download(["large-v3-turbo", "large-v3"])
    worker = dialog._active_local_model_download_thread
    assert worker is not None
    try:
        assert started.wait(timeout=15.0)
        app.processEvents()

        assert dialog.cancel_model_downloads_button.isEnabled() is True
        dialog._cancel_local_model_downloads()
        assert dialog.local_models_action_label.text().startswith("Canceling")
        worker.join(timeout=15.0)
        assert not worker.is_alive()
    finally:
        if worker.is_alive():
            release.set()
            worker.join(timeout=15.0)
    _wait_for_qt(
        lambda: dialog._active_local_model_download_thread is None,
        "Download cancellation did not reach the Models tab.",
    )

    assert process.terminated is True
    assert waits and all(thread is worker for thread in waits)
    assert dialog.cancel_model_downloads_button.isEnabled() is False
    assert "Download canceled" in dialog.local_models_action_label.text()
    assert "1 incomplete file" in dialog.local_models_action_label.text()
    assert "2.0 MB" in dialog.local_models_action_label.text()
    active, queued, running = dialog._local_model_download_snapshot()
    assert active is None
    assert queued == []
    assert running is False
    _ = app


def test_local_model_download_progress_shows_percent_speed_and_queue(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    with dialog._local_model_download_lock:
        dialog._local_model_download_active = ("large-v3", "")
        dialog._local_model_download_queue = [("large-v3-turbo", "")]
        dialog._local_model_download_worker_running = True
    from stt_app.config import PINNED_MODEL_FILES, PinnedFile, PinnedModelFiles
    from stt_app.local_model_download import DownloadBytesSample

    monkeypatch.setitem(
        PINNED_MODEL_FILES,
        "large-v3",
        PinnedModelFiles("revision", {"weights": PinnedFile(486_000_000, "")}),
    )
    dialog._local_model_download_speed_tracker.reset(
        "large-v3",
        142_000_000,
        from_downloader=True,
        rate_bytes=100_000_000,
        now=10.0,
    )
    monkeypatch.setattr(
        dialog,
        "_download_sample",
        lambda **_kwargs: DownloadBytesSample(
            242_000_000, 486_000_000, 12.0, 200_000_000
        ),
    )
    monkeypatch.setattr("stt_app.settings_dialog.time.monotonic", lambda: 12.0)

    dialog._refresh_local_model_download_progress()

    assert dialog.local_model_download_progress_bar.isHidden() is False
    assert dialog.local_model_download_progress_bar.value() == 50
    shown = dialog.local_models_action_label.text()
    assert "242 of 486 MB" in shown
    assert "(50%)" in shown
    assert "50.0 MB/s" in shown
    assert "400.0 Mbit/s" in shown
    # The queue has a line of its own now, naming what starts next by the
    # name the list shows rather than by a bare count.
    assert dialog.local_model_download_queue_label.text() == "Next: large-v3-turbo"
    assert dialog.local_model_download_queue_label.isHidden() is False
    _ = app


def test_download_selected_is_disabled_when_selection_is_cached(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3-turbo"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, "large-v3-turbo", cached=True)

    _select_local_model_names(dialog, "large-v3-turbo")

    assert dialog.download_selected_models_button.isEnabled() is False
    assert dialog.delete_selected_model_button.isEnabled() is True

    _select_local_model_names(dialog, "large-v3-turbo", "large-v3")

    assert dialog.download_selected_models_button.isEnabled() is True
    assert dialog.delete_selected_model_button.isEnabled() is True
    _ = app


@pytest.mark.parametrize("benchmark_vad", [False, True])
def test_benchmark_tab_runs_for_installed_models(monkeypatch, tmp_path, benchmark_vad):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    captured_kwargs = {}

    def _fake_run_benchmark_cases(**kwargs):
        captured_kwargs.update(kwargs)
        return [
            BenchmarkCase(
                model="large-v3",
                device="auto",
                compute_type="int8",
                download_seconds=0.0,
                load_seconds=0.45,
                runs=[
                    BenchmarkRun(
                        run_index=1,
                        seconds=1.2,
                        audio_duration_seconds=2.0,
                        real_time_factor=0.6,
                        transcript_chars=12,
                        transcript_words=2,
                        detected_language="en",
                        language_probability=0.98,
                    )
                ],
            )
        ]

    monkeypatch.setattr(
        "stt_app.settings_dialog.run_benchmark_cases",
        _fake_run_benchmark_cases,
    )

    store = _FakeSettingsStore(
        AppSettings(
            vad_enabled=not benchmark_vad,
            model_speech_detection_enabled=not benchmark_vad,
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    dialog._refresh_benchmark_history_list()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)
    dialog._set_benchmark_audio_path(str(audio_path))
    dialog.benchmark_vad_checkbox.setChecked(benchmark_vad)

    assert dialog.benchmark_models_list.count() == 1
    assert dialog.run_benchmark_button.isEnabled() is True

    dialog._run_local_benchmark()

    assert dialog.benchmark_results_table.rowCount() == 1
    # Column 0 is the run order; model and resolved device follow it.
    assert dialog.benchmark_results_table.item(0, 0).text() == "1"
    assert dialog.benchmark_results_table.item(0, 1).text() == "large-v3"
    assert dialog.benchmark_results_table.item(0, 2).text() == "auto"
    assert captured_kwargs["webgpu_devices"] == ["auto"]
    assert captured_kwargs["vad_filter"] is benchmark_vad
    assert dialog.benchmark_summary_text.toPlainText().startswith("Benchmark summary:")
    assert "Benchmark details:" in dialog.benchmark_summary_text.toPlainText()
    assert "System details:" in dialog.benchmark_summary_text.toPlainText()
    assert "Benchmark finished" in dialog.benchmark_status_label.text()
    assert dialog.benchmark_history_list.count() == 1
    assert dialog.export_benchmark_results_button.isEnabled() is True
    _ = app


def test_a_crashed_benchmark_child_keeps_the_cases_it_already_streamed(
    monkeypatch, tmp_path
):
    """Every model already measured was thrown away when the worker died.

    The cancel arm passes its completed cases through and they are saved; the
    failure arm passed `[]`. `benchmark_process` even raises with a message
    counting what was about to be discarded. The Results table still showed
    those rows -- they arrive through the case callback -- but nothing reached
    Benchmark History, Export stayed disabled, and the Details overview kept
    reading "Status: Running", which contradicts two on-screen promises that
    partial runs are saved automatically.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    def _crashing_run(**kwargs):
        kwargs["case_callback"](
            BenchmarkCase(
                model="large-v3",
                device="auto",
                compute_type="int8",
                download_seconds=0.0,
                load_seconds=0.45,
                runs=[
                    BenchmarkRun(
                        run_index=1,
                        seconds=1.2,
                        audio_duration_seconds=2.0,
                        real_time_factor=0.6,
                        transcript_chars=12,
                        transcript_words=2,
                        detected_language="en",
                        language_probability=0.98,
                    )
                ],
            )
        )
        raise RuntimeError(
            "Benchmark worker exited with code 1 after streaming 1 completed case(s)"
        )

    monkeypatch.setattr("stt_app.settings_dialog.run_benchmark_cases", _crashing_run)

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    dialog._refresh_benchmark_history_list()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)
    dialog._set_benchmark_audio_path(str(audio_path))

    dialog._run_local_benchmark()

    assert dialog.benchmark_results_table.rowCount() == 1
    assert dialog.benchmark_history_list.count() == 1, (
        "the measured case was discarded instead of saved"
    )
    assert dialog.export_benchmark_results_button.isEnabled() is True
    summary = dialog.benchmark_summary_text.toPlainText()
    assert "Status: Failed" in summary, summary
    assert "Status: Running" not in summary
    status = dialog.benchmark_status_label.text()
    assert "stopped early" in status, status
    assert "exited with code 1" in status, status
    _ = app


def _benchmark_dialog(monkeypatch, tmp_path):
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    dialog._refresh_benchmark_history_list()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)
    dialog._set_benchmark_audio_path(str(audio_path))
    return dialog


def test_a_benchmark_worker_that_dies_outside_its_handlers_still_frees_the_dialog(
    monkeypatch, tmp_path
):
    """`benchmark_finished` is the only way this thread hands control back.

    It is what clears `_active_benchmark_thread`, and while that is set the
    dialog counts as busy: Run stays disabled, Cancel stays enabled, and
    `reload_from_store` is deferred -- for the life of the app, because the
    settings dialog is never recreated. Anything the two `except` arms cannot
    catch (a `BaseException`, or a `_benchmark_summary` call inside the arms
    themselves) left exactly that state.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _dies_hard(**_kwargs):
        raise KeyboardInterrupt("worker interrupted")

    monkeypatch.setattr("stt_app.settings_dialog.run_benchmark_cases", _dies_hard)
    dialog = _benchmark_dialog(monkeypatch, tmp_path)

    with pytest.raises(KeyboardInterrupt):
        dialog._run_local_benchmark()

    assert dialog._active_benchmark_thread is None, (
        "the dialog stayed busy for the rest of the session"
    )
    assert dialog._benchmark_cancel_event is None
    assert dialog.run_benchmark_button.isEnabled() is True
    _ = app


def test_a_successful_benchmark_reports_success_exactly_once(monkeypatch, tmp_path):
    """The guard must not pre-empt the result it is guarding.

    A `finally` runs before anything that follows the whole statement, so with
    the success emit placed after the block the guard fired its failure first
    and the real result arrived second, on every successful run. It lives in an
    `else` clause instead.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    case = BenchmarkCase(
        model="large-v3",
        device="auto",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.45,
        runs=[
            BenchmarkRun(
                run_index=1,
                seconds=1.2,
                audio_duration_seconds=2.0,
                real_time_factor=0.6,
                transcript_chars=12,
                transcript_words=2,
                detected_language="en",
                language_probability=0.98,
            )
        ],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.run_benchmark_cases",
        lambda **kwargs: [case],
    )
    dialog = _benchmark_dialog(monkeypatch, tmp_path)

    finished: list[tuple[bool, str]] = []
    dialog.benchmark_finished.connect(
        lambda success, text, payload: finished.append(
            (success, str(payload.get("status")) if isinstance(payload, dict) else "")
        )
    )

    dialog._run_local_benchmark()

    assert finished == [(True, "completed")], finished
    assert "Status: Failed" not in dialog.benchmark_summary_text.toPlainText()
    _ = app


def _dialog_with_store(settings: AppSettings):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(settings)
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    return dialog, store, app


def test_a_settings_save_keeps_a_language_the_overlay_picked_meanwhile():
    """The overlay's Lang button writes `language_mode` straight to the store.

    Settings is non-modal and only reloads while it is hidden, so its language
    combo still shows the dialog-open snapshot. Saving wrote that snapshot
    back, reverting a language the user had just chosen on the overlay -- and
    `controller.reload_settings` then pushed the reverted value back onto the
    overlay button. The three widget-less fields the overlay owns were already
    handled; this is the fourth, and the only one with a widget here.
    """
    dialog, store, app = _dialog_with_store(AppSettings(language_mode="auto"))
    # The overlay picks German while the dialog is open.
    store._settings = dataclasses.replace(store._settings, language_mode="de")

    dialog._save()

    # The property is what the store holds afterwards, not that a write
    # happened: nothing in the dialog was touched, so the honest save is no
    # save at all, and the pick survives either way.
    assert store.load().language_mode == "de", (
        "the save reverted the overlay's language pick"
    )
    assert store.saved is None, (
        "a save with no dialog change rewrote the file it had just read"
    )
    dialog.deleteLater()
    _ = app


def test_saving_api_keys_keeps_a_language_the_overlay_picked_meanwhile():
    """Saving keys expresses no intent about the language at all."""
    dialog, store, app = _dialog_with_store(AppSettings(language_mode="auto"))
    store._settings = dataclasses.replace(store._settings, language_mode="de")

    dialog._save_api_keys_only()

    assert store.load().language_mode == "de"
    assert store.saved is None, (
        "a key save that changed no metadata still rewrote settings.json"
    )
    dialog.deleteLater()
    _ = app


def test_a_language_the_user_really_changed_still_wins():
    """Deferring must apply only while the combo is untouched."""
    # A model that offers more than "auto"; the shipped default (the
    # TurboCTC) deliberately offers nothing else.
    dialog, store, app = _dialog_with_store(
        AppSettings(model_size="large-v3", language_mode="auto")
    )
    choices = [
        dialog.language_combo.itemData(i) for i in range(dialog.language_combo.count())
    ]
    picked = [str(choice) for choice in choices if choice and str(choice) != "auto"]
    # Two *different* options. Taking the first one and hardcoding "de" for the
    # store made both equal (the list starts "auto", "de", "en"), so the mutant
    # that defers unconditionally returned the expected value and survived.
    explicit, overlay_pick = picked[0], picked[1]
    assert explicit != overlay_pick
    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData(explicit))
    # And the overlay picks something else at the same time.
    store._settings = dataclasses.replace(store._settings, language_mode=overlay_pick)

    dialog._save()

    assert store.saved is not None
    assert store.saved.language_mode == explicit, (
        "an explicit combo change was overridden by the stored value"
    )
    dialog.deleteLater()
    _ = app


def test_persisting_the_history_limit_keeps_what_the_overlay_wrote(tmp_path):
    """The third write path in this dialog, and the only one still stale.

    Reached from History > Import > "import all and set unlimited". It wrote
    `_loaded_settings`, the dialog-open snapshot, so importing history reverted
    the overlay's opacity, pin state and language. The standalone History
    dialog's twin loads fresh and always did.
    """
    dialog, store, app = _dialog_with_store(
        AppSettings(language_mode="auto", overlay_opacity_percent=100)
    )
    store._settings = dataclasses.replace(
        store._settings,
        language_mode="de",
        overlay_opacity_percent=42,
        overlay_always_on_top=False,
    )

    assert dialog._persist_history_limit_now(0) is True

    assert store.saved is not None
    assert store.saved.history_max_items == 0
    assert store.saved.language_mode == "de"
    assert store.saved.overlay_opacity_percent == 42
    assert store.saved.overlay_always_on_top is False
    dialog.deleteLater()
    _ = app


def test_benchmark_results_table_and_summary_are_resizable():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    app.processEvents()

    splitter = dialog.benchmark_results_splitter
    assert isinstance(splitter, QtWidgets.QSplitter)
    assert splitter.orientation() == QtCore.Qt.Vertical
    assert splitter.childrenCollapsible() is False
    assert splitter.widget(0) is dialog.benchmark_results_table
    assert splitter.widget(1) is dialog.benchmark_summary_text
    assert (
        dialog.benchmark_results_table.horizontalScrollMode()
        == QtWidgets.QAbstractItemView.ScrollPerPixel
    )
    assert (
        dialog.benchmark_results_table.verticalScrollMode()
        == QtWidgets.QAbstractItemView.ScrollPerPixel
    )
    assert splitter.sizes()[0] > 0
    assert splitter.sizes()[1] > 0
    _ = app


def test_benchmark_tab_hosts_history_and_results_directly():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.resize(900, 760)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    app.processEvents()

    # History and results are viewed directly in the Benchmark tab (no
    # pop-out window needed): the tab's splitter hosts exactly those two
    # sections, so they stay visible while a benchmark runs.
    splitter = dialog.benchmark_main_splitter
    assert isinstance(splitter, QtWidgets.QSplitter)
    assert splitter.orientation() == QtCore.Qt.Vertical
    assert splitter.childrenCollapsible() is False
    assert splitter.count() == 2
    assert splitter.indexOf(dialog.benchmark_history_list.parentWidget()) == 0
    # The results box holds a `BenchmarkResultsPanel`, which owns the splitter
    # between the table and the details view, so the box is the panel's parent.
    assert splitter.indexOf(dialog.benchmark_results_panel.parentWidget()) == 1
    assert (
        dialog.benchmark_results_splitter.parentWidget()
        is dialog.benchmark_results_panel
    )
    assert dialog.benchmark_history_list.minimumHeight() >= 90

    note_bottom = dialog.benchmark_history_note_label.mapTo(
        dialog,
        QtCore.QPoint(0, dialog.benchmark_history_note_label.height()),
    ).y()
    list_top = dialog.benchmark_history_list.mapTo(dialog, QtCore.QPoint()).y()
    list_bottom = dialog.benchmark_history_list.mapTo(
        dialog,
        QtCore.QPoint(0, dialog.benchmark_history_list.height()),
    ).y()
    actions_top = dialog.open_benchmark_results_window_button.mapTo(
        dialog,
        QtCore.QPoint(),
    ).y()
    assert note_bottom <= list_top
    assert list_bottom <= actions_top

    # The Benchmark tab is a scroll area that never scrolls sideways: the
    # splitter manages the space until the page's minimum height, and a
    # shorter dialog scrolls it.
    tab_widget = dialog.tabs.widget(dialog._benchmark_tab_index)
    assert isinstance(tab_widget, QtWidgets.QScrollArea)
    assert tab_widget.horizontalScrollBarPolicy() == QtCore.Qt.ScrollBarAlwaysOff

    # The header row exposes a button to open the "Run Benchmark" window and
    # a status label that is visible without opening that window.
    assert dialog.open_benchmark_window_button.text() == "Run Benchmark..."
    assert dialog.benchmark_status_label.isVisible() is True

    # Run controls (model selection, run options, run/cancel) live only in
    # the pop-out window, not in the tab.
    dialog._open_benchmark_window()
    app.processEvents()

    assert dialog.benchmark_window.windowTitle() == "Run Benchmark"
    assert dialog.benchmark_setup_scroll.widget() is dialog.benchmark_setup_box
    assert dialog.benchmark_options_box.isVisible() is False
    assert dialog.benchmark_options_toggle.text().endswith("Show Run Options")

    dialog.benchmark_options_toggle.click()

    assert dialog.benchmark_options_box.isVisible() is True
    assert dialog.benchmark_options_toggle.text().endswith("Hide Run Options")
    _ = app


def test_rejecting_settings_hides_benchmark_window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    dialog._open_benchmark_window()
    app.processEvents()
    assert dialog.benchmark_window.isVisible() is True

    dialog.reject()
    app.processEvents()

    assert dialog.isVisible() is False
    assert dialog.benchmark_window.isVisible() is False


def test_rejecting_settings_hides_a_benchmark_results_window(tmp_path):
    """A pop-out results window is a `Qt.Window` child, like the run window."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    entry = BenchmarkHistoryEntry.new(
        status="completed",
        summary="Benchmark summary:\nsmall",
        options=BenchmarkOptions(
            audio_path="C:/sample.wav",
            audio_name="sample.wav",
            model_names=["large-v3"],
            device="auto",
            compute_type="int8",
            webgpu_devices=["auto"],
            runs=1,
            beam_size=5,
            language="auto",
            vad_filter=False,
            warmup=False,
            threads=0,
        ),
        cases=[],
    )
    dialog.show()
    dialog._open_benchmark_results_window(entry)
    app.processEvents()
    window = dialog._benchmark_result_windows[entry.identity_key()]
    assert window.isVisible() is True

    dialog.reject()
    app.processEvents()

    assert dialog.isVisible() is False
    assert window.isVisible() is False
    # Hiding is not closing: the window keeps its place, so reopening the same
    # entry raises this one instead of building a second.
    assert dialog._benchmark_result_windows[entry.identity_key()] is window
    window.close()
    app.processEvents()
    _ = tmp_path


def test_reopen_reload_is_deferred_while_dialog_work_is_busy():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(mode="batch")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    streaming_index = dialog.mode_combo.findData("streaming")
    dialog.mode_combo.setCurrentIndex(streaming_index)
    dialog.openai_key_edit.setText("unsaved-key")
    dialog._provider_pending_clear.add("groq")
    dialog._active_benchmark_thread = object()

    dialog.reload_from_store()

    assert dialog.mode_combo.currentData() == "streaming"
    assert dialog.openai_key_edit.text() == "unsaved-key"
    assert "groq" in dialog._provider_pending_clear

    dialog._active_benchmark_thread = None
    dialog.reload_from_store()

    assert dialog.mode_combo.currentData() == "batch"
    assert dialog.openai_key_edit.text() == ""
    assert dialog._provider_pending_clear == set()
    _ = app


def test_insecure_storage_checkbox_only_mutates_secret_store_on_save():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _TrackingSecretStore(_FakeSecretStore):
        def __init__(self):
            super().__init__()
            self.option_calls: list[bool] = []

        def set_insecure_fallback_enabled(self, enabled: bool) -> None:
            self.option_calls.append(bool(enabled))

    settings_store = _FakeSettingsStore(AppSettings())
    secrets = _TrackingSecretStore()
    dialog = SettingsDialog(
        settings_store=settings_store,
        secret_store=secrets,
        app_logger=_FakeLogger(),
    )

    dialog.insecure_key_storage_checkbox.setChecked(True)
    emitted: list[bool] = []
    dialog.settings_changed.connect(lambda: emitted.append(True))

    assert secrets.option_calls == []
    assert settings_store.saved is None
    assert "when you save" in dialog.key_storage_status_label.text()

    dialog._save_api_keys_only()

    assert secrets.option_calls == [True]
    assert settings_store.saved is not None
    assert settings_store.saved.allow_insecure_key_storage is True
    assert "is enabled" in dialog.key_storage_status_label.text()
    assert emitted == [True]
    _ = app


def test_failed_key_set_and_delete_are_not_reported_as_changes():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _FailingSecretStore(_FakeSecretStore):
        def set_api_key(self, provider: str, key: str) -> None:
            raise RuntimeError("set blocked")

        def delete_api_key(self, provider: str) -> None:
            raise RuntimeError("delete blocked")

    secrets = _FailingSecretStore()
    secrets._values["groq"] = "stored-key"
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=secrets,
        app_logger=_FakeLogger(),
    )
    dialog.openai_key_edit.setText("new-key")

    _states, errors, changed, staged, _routes = dialog._persist_provider_key_changes()

    assert changed == []
    assert staged == {}
    assert errors == ["OpenAI: set blocked"]
    assert dialog.openai_key_edit.text() == "new-key"

    dialog.openai_key_edit.clear()
    dialog._mark_provider_key_for_clear("groq")
    _states, errors, changed, staged, _routes = dialog._persist_provider_key_changes()

    assert changed == []
    assert staged == {}
    assert errors == ["Groq delete: delete blocked"]
    assert "groq" in dialog._provider_pending_clear
    _ = app


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
@pytest.mark.parametrize("committed_mode", [False, True])
def test_failed_storage_mode_save_retains_committed_key_access(
    tmp_path, monkeypatch, save_method, committed_mode
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _ReadOnlySettings(_FakeSettingsStore):
        def save(self, _settings):
            raise PermissionError("settings are read-only")

    store = _ReadOnlySettings(AppSettings(allow_insecure_key_storage=committed_mode))
    secrets = KeyringSecretStore(
        keyring_backend=SimpleNamespace(get_password=lambda *_: None),
        legacy_service_names=(),
    )
    secrets._write_insecure_store({"groq": "fallback-key"})
    secrets.set_insecure_fallback_enabled(committed_mode)
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    dialog.insecure_key_storage_checkbox.setChecked(not committed_mode)

    getattr(dialog, save_method)()

    assert dialog.insecure_key_storage_checkbox.isChecked() is not committed_mode
    assert store.load().allow_insecure_key_storage is committed_mode
    assert secrets.insecure_fallback_enabled is committed_mode
    assert secrets.get_api_key("groq") == ("fallback-key" if committed_mode else None)
    _ = app


def _refusing_keyring():
    def refuse(_service, _provider, value):
        raise PermissionError(f"The vault refused to save {value}")

    return SimpleNamespace(get_password=lambda *_: None, set_password=refuse)


def _memory_keyring():
    vault = {}

    def set_password(service, name, value):
        vault[service, name] = value

    return vault, SimpleNamespace(
        get_password=lambda service, name: vault.get((service, name)),
        set_password=set_password,
    )


def _storage_mode_session(tmp_path, monkeypatch, settings, keyring):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    store = SettingsStore(tmp_path / "settings.json")
    store.save(settings)
    secrets = KeyringSecretStore(keyring_backend=keyring, legacy_service_names=())
    secrets._write_insecure_store({"groq": "fallback-key"})
    secrets.set_insecure_fallback_enabled(settings.allow_insecure_key_storage)
    hotkeys = FakeHotkeyManager()
    controller, _app = make_controller(
        settings_store=store, secret_store=secrets, hotkey_manager=hotkeys
    )
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )

    def refuse_read():
        raise PermissionError("primary settings are locked during the notification")

    def reload_while_locked():
        with monkeypatch.context() as locked:
            locked.setattr(store, "load_for_edit", refuse_read)
            controller.on_settings_changed()

    def build_groq(settings, *, secret_store):
        assert settings.engine == "groq"
        # Groq's factory reads the key without creating the SDK client.
        return create_transcriber(settings, secret_store=secret_store)

    monkeypatch.setattr(controller_module, "create_transcriber", build_groq)
    dialog.provider_keys_changed.connect(controller.invalidate_transcriber_credentials)
    dialog.settings_changed.connect(reload_while_locked)
    return store, secrets, hotkeys, controller, dialog


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
@pytest.mark.parametrize("provider", ["custom", "azure"])
@pytest.mark.parametrize("case", ["queued", "leased", "failed", "staged"])
def test_saved_static_key_cannot_cross_endpoints(
    tmp_path, monkeypatch, save_method, provider, case
):
    def endpoint(name):
        if provider == "azure":
            return f"https://{name}.cognitiveservices.azure.com"
        return f"https://{name}.example.invalid/v1"

    endpoint_field = f"{provider}_endpoint"
    old = AppSettings(engine=provider, **{endpoint_field: endpoint("a")})
    store = SettingsStore(tmp_path / "settings.json")
    store.save(old)
    vault, backend = _memory_keyring()
    secrets = KeyringSecretStore(keyring_backend=backend, legacy_service_names=())
    secrets.set_api_key(provider, "synthetic-key-a")
    controller, _app = make_controller(settings_store=store, secret_store=secrets)
    monkeypatch.setattr(controller_module, "create_transcriber", create_transcriber)
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    dialog.provider_keys_changed.connect(controller.invalidate_transcriber_credentials)
    dialog.settings_changed.connect(controller.on_settings_changed)
    held = controller._acquire_transcriber_runtime(controller.settings)

    original_save = store.save

    def refuse_route_changes(settings):
        if getattr(settings, endpoint_field) == endpoint("b"):
            raise PermissionError("settings are read-only")
        original_save(settings)

    try:
        if case != "leased":
            held.release()
        if case == "staged":
            vault.clear()
            backend.set_password = _refusing_keyring().set_password
            dialog.insecure_key_storage_checkbox.setChecked(True)
        getattr(dialog, f"{endpoint_field}_edit").setText(endpoint("b"))
        dialog._provider_key_edits[provider].setText("synthetic-key-b")
        failed = case in {"failed", "staged"}
        with monkeypatch.context() as settings_failure:
            if failed:
                settings_failure.setattr(store, "save", refuse_route_changes)
            getattr(dialog, save_method)()

        assert held.transcriber._api_key == "synthetic-key-a"
        assert getattr(store.load(), endpoint_field) == endpoint("a" if failed else "b")
        assert store.load().allow_insecure_key_storage is (case == "staged")
        with pytest.raises(TranscriptionError, match="key is missing"):
            controller._acquire_transcriber_runtime(old).release()
        if failed:
            getattr(dialog, save_method)()
        held.release()

        restart_store = KeyringSecretStore(
            keyring_backend=backend, legacy_service_names=()
        )
        restart_store.set_insecure_fallback_enabled(
            store.load().allow_insecure_key_storage
        )
        with pytest.raises(TranscriptionError, match="key is missing"):
            create_transcriber(old, secret_store=restart_store)
        current = create_transcriber(store.load(), secret_store=restart_store)
        assert current._api_key == "synthetic-key-b"
    finally:
        held.release()
        controller.shutdown()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
@pytest.mark.parametrize("provider", ["custom", "azure"])
@pytest.mark.parametrize("storage", ["keyring", "insecure"])
def test_endpoint_only_save_keeps_raw_credentials_at_original_route(
    tmp_path, monkeypatch, save_method, provider, storage
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    field = f"{provider}_endpoint"
    flag = f"has_{provider}_key"
    old, new = (
        ("a-resource", "b-resource")
        if provider == "azure"
        else ("https://a.example.invalid/v1", "https://b.example.invalid/v1")
    )
    store = SettingsStore(tmp_path / "settings.json")
    store.save(AppSettings(engine=provider, **{field: old, flag: True}))
    assert f"{provider}_legacy_key_digest" not in json.loads(
        store.path.read_text(encoding="utf-8")
    )
    _, backend = _memory_keyring()
    secrets = KeyringSecretStore(keyring_backend=backend, legacy_service_names=())
    raw_key = "synthetic-raw-credential"
    if storage == "keyring":
        secrets.set_api_key(provider, raw_key)
    else:
        secrets._write_insecure_store({provider: raw_key})

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    stale = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    route_widget = getattr(dialog, f"{field}_edit")
    key_widget = dialog._provider_key_edits[provider]
    if storage == "keyring":
        assert dialog._connection_test_snapshot(provider, key_widget).api_key == raw_key

    route_widget.setText(new)
    assert not dialog._connection_test_snapshot(provider, key_widget).api_key
    getattr(dialog, save_method)()
    if storage == "insecure":
        dialog.insecure_key_storage_checkbox.setChecked(True)
        getattr(dialog, save_method)()
    getattr(stale, save_method)()

    reopened_settings = SettingsStore(store.path).load()
    reopened_secrets = KeyringSecretStore(
        keyring_backend=backend, legacy_service_names=()
    )
    reopened_secrets.set_insecure_fallback_enabled(
        reopened_settings.allow_insecure_key_storage
    )
    assert getattr(reopened_settings, field) == new
    assert old not in getattr(reopened_settings, f"{provider}_legacy_key_digest")
    assert not dialog._connection_test_snapshot(provider, key_widget).api_key
    assert not getattr(reopened_settings, flag)
    with pytest.raises(TranscriptionError, match="key is missing"):
        create_transcriber(reopened_settings, secret_store=reopened_secrets)

    route_widget.setText(old)
    getattr(dialog, save_method)()
    restored = create_transcriber(store.load(), secret_store=reopened_secrets)
    assert restored._api_key == raw_key
    _ = app


def test_newly_saved_route_wins_over_an_in_flight_legacy_key_flag(
    tmp_path, monkeypatch
):
    old = "https://old.example.invalid/v1"
    new = "https://new.example.invalid/v1"
    store = SettingsStore(tmp_path / "settings.json")
    store.save(AppSettings(custom_endpoint=old))
    _, backend = _memory_keyring()
    secrets = KeyringSecretStore(keyring_backend=backend, legacy_service_names=())
    secrets.set_api_key("custom", "synthetic-raw-credential")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    stale = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    edited = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    edited.custom_endpoint_edit.setText(new)
    commit = stale._commit_dialog_edits

    def move_route_before_commit(*args, **kwargs):
        edited._save_api_keys_only()
        return commit(*args, **kwargs)

    monkeypatch.setattr(stale, "_commit_dialog_edits", move_route_before_commit)
    stale._save()

    saved = store.load()
    assert saved.custom_endpoint == new
    assert not saved.has_custom_key
    assert saved.allows_legacy_endpoint_key("custom", old)
    assert not saved.allows_legacy_endpoint_key("custom", new)
    _ = app


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
@pytest.mark.parametrize(
    ("provider", "initial", "replacement", "unused"),
    [
        (
            "custom",
            "https://a.example.invalid/v1",
            "https://b.example.invalid/v1",
            "https://c.example.invalid/v1",
        ),
        ("azure", "synthetic-a", "synthetic-b", "synthetic-c"),
    ],
)
def test_endpoint_credential_reads_follow_the_widget_and_saves_follow_its_route(
    monkeypatch, save_method, provider, initial, replacement, unused
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    field = f"{provider}_endpoint"
    flag = f"has_{provider}_key"
    store = _FakeSettingsStore(
        AppSettings(engine=provider, **{field: initial, flag: True})
    )
    _, backend = _memory_keyring()
    secrets = KeyringSecretStore(keyring_backend=backend, legacy_service_names=())
    # The old format still serves the active endpoint without a rewrite.
    secrets.set_api_key(provider, "legacy-synthetic-key")
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    stale = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    key_input = dialog._provider_key_edits[provider]
    widget = getattr(dialog, f"{field}_edit")

    def assert_widget_key(expected):
        assert dialog._connection_test_snapshot(provider, key_input).api_key == expected
        if provider == "custom":
            assert dialog._models_fetch_snapshot(provider)["api_key"] == expected

    assert_widget_key("legacy-synthetic-key")
    widget.setText(replacement)
    assert_widget_key("")
    assert not dialog._provider_test_buttons[provider].isEnabled()
    key_input.setText("replacement-synthetic-key")
    assert_widget_key("replacement-synthetic-key")
    assert dialog._provider_test_buttons[provider].isEnabled()
    getattr(dialog, save_method)()
    assert key_input.text() == ""
    assert_widget_key("replacement-synthetic-key")

    getattr(stale, save_method)()
    assert getattr(store.load(), field) == replacement
    assert getattr(store.load(), flag)
    stale._provider_key_edits[provider].setText("stale-synthetic-key")
    getattr(stale, save_method)()
    assert stale._provider_key_edits[provider].text() == "stale-synthetic-key"
    assert "saved endpoint changed" in stale.key_storage_status_label.text()
    assert (
        secrets.get_endpoint_api_key(provider, replacement)
        == "replacement-synthetic-key"
    )

    widget.setText(initial)
    assert_widget_key("")
    assert dialog._provider_status_labels[provider].text() == "Different endpoint"
    assert dialog._provider_remove_buttons[provider].isEnabled()
    widget.setText(unused)
    getattr(dialog, save_method)()
    assert getattr(store.load(), field) == unused
    assert not getattr(store.load(), flag)
    assert (
        secrets.get_endpoint_api_key(provider, replacement)
        == "replacement-synthetic-key"
    )

    def fail_source(*_args, **_kwargs):
        raise OSError("credential source unreadable")

    monkeypatch.setattr(secrets, "get_endpoint_api_key_source", fail_source)
    dialog._refresh_provider_key_status(provider)
    assert not dialog._provider_test_buttons[provider].isEnabled()
    assert dialog._provider_status_labels[provider].text() == "Not configured"
    _ = app


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
@pytest.mark.parametrize("case", ["committed", "leased", "failed"])
def test_storage_opt_out_controls_new_jobs_with_stale_settings(
    tmp_path, monkeypatch, save_method, case
):
    running = AppSettings(
        engine="groq", allow_insecure_key_storage=True, has_groq_key=True
    )
    store, secrets, hotkeys, controller, dialog = _storage_mode_session(
        tmp_path, monkeypatch, running, _refusing_keyring()
    )
    held = controller._acquire_transcriber_runtime(controller.settings)
    close_calls = []
    monkeypatch.setattr(held.transcriber, "close", lambda: close_calls.append(True))

    def refuse_save(_settings):
        raise PermissionError("settings are read-only")

    try:
        assert held.transcriber._api_key == "fallback-key"
        if case != "leased":
            held.release()
        if case == "failed":
            monkeypatch.setattr(store, "save", refuse_save)
        dialog.insecure_key_storage_checkbox.setChecked(False)
        getattr(dialog, save_method)()

        assert controller.settings == running
        assert hotkeys.calls == []
        assert store.load().allow_insecure_key_storage == (case == "failed")
        assert secrets.insecure_fallback_enabled == (case == "failed")
        if case == "failed":
            again = controller._acquire_transcriber_runtime(controller.settings)
            try:
                assert again.transcriber is held.transcriber
                assert not close_calls
            finally:
                again.release()
            return
        if case == "leased":
            with pytest.raises(TranscriptionError, match="Groq API key is missing"):
                controller._acquire_transcriber_runtime(controller.settings)
            assert not close_calls
            held.release()
        with pytest.raises(TranscriptionError, match="Groq API key is missing"):
            controller._acquire_transcriber_runtime(controller.settings)
        assert close_calls == [True]
    finally:
        held.release()
        controller.shutdown()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
@pytest.mark.parametrize("primary_issue", ["unreadable", "missing"])
def test_storage_opt_out_survives_failed_backup_refresh_and_primary_loss(
    tmp_path, monkeypatch, files_no_read_gets_past, save_method, primary_issue
):
    settings = AppSettings(
        engine="groq",
        allow_insecure_key_storage=True,
        has_groq_key=True,
        history_max_items=0,
    )
    keyring = _refusing_keyring()
    store, secrets, _hotkeys, controller, dialog = _storage_mode_session(
        tmp_path, monkeypatch, settings, keyring
    )
    backup = backup_path(store.path)
    write = persistence.atomic_write_text

    def refuse_backup(file, *args, **kwargs):
        if file == backup:
            raise PermissionError("backup refresh refused")
        return write(file, *args, **kwargs)

    try:
        with monkeypatch.context() as fault:
            fault.setattr(persistence, "atomic_write_text", refuse_backup)
            dialog.insecure_key_storage_checkbox.setChecked(False)
            getattr(dialog, save_method)()
        assert not secrets.insecure_fallback_enabled
        assert store.load().history_max_items == 0

        def assert_restarted_fallback_is_disabled():
            restarted_secrets = KeyringSecretStore(
                keyring_backend=keyring, legacy_service_names=()
            )
            assert restarted_secrets.get_api_key_source("groq") == "insecure-disabled"
            restarted, _app = make_controller(
                settings_store=SettingsStore(store.path), secret_store=restarted_secrets
            )
            try:
                assert not restarted.settings.allow_insecure_key_storage
                assert restarted_secrets.get_api_key("groq") is None
            finally:
                restarted.shutdown()

        if primary_issue == "missing":
            store.path.unlink()
            assert_restarted_fallback_is_disabled()
        else:
            with files_no_read_gets_past(store.path):
                assert_restarted_fallback_is_disabled()
    finally:
        controller.shutdown()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_committing_storage_mode_keeps_a_loaded_local_runtime(
    tmp_path, monkeypatch, save_method
):
    _store, secrets, _hotkeys, controller, dialog = _storage_mode_session(
        tmp_path,
        monkeypatch,
        AppSettings(allow_insecure_key_storage=True),
        _refusing_keyring(),
    )
    close_calls = []
    monkeypatch.setattr(
        controller_module,
        "create_transcriber",
        lambda *args, **kwargs: SimpleNamespace(close=lambda: close_calls.append(True)),
    )
    held = controller._acquire_transcriber_runtime(controller.settings)
    held.release()
    try:
        dialog.insecure_key_storage_checkbox.setChecked(False)
        getattr(dialog, save_method)()
        assert not secrets.insecure_fallback_enabled
        again = controller._acquire_transcriber_runtime(controller.settings)
        try:
            assert again.transcriber is held.transcriber
            assert not close_calls
        finally:
            again.release()
    finally:
        controller.shutdown()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_committed_opt_in_rebuilds_remote_runtime_after_plaintext_publish_fails(
    tmp_path, monkeypatch, save_method
):
    keyring = _refusing_keyring()
    vault = {"groq": "vault-key"}
    keyring.get_password = lambda _service, provider: vault.get(provider)
    store, secrets, _hotkeys, controller, dialog = _storage_mode_session(
        tmp_path, monkeypatch, AppSettings(engine="groq", has_groq_key=True), keyring
    )

    def refuse_publish(_payload):
        raise PermissionError("plaintext credential file is locked")

    try:
        held = controller._acquire_transcriber_runtime(controller.settings)
        try:
            assert held.transcriber._api_key == "vault-key"
        finally:
            held.release()
        vault.clear()
        monkeypatch.setattr(secrets, "_write_insecure_store", refuse_publish)
        dialog.insecure_key_storage_checkbox.setChecked(True)
        dialog.openai_key_edit.setText("staged-key")
        getattr(dialog, save_method)()

        assert store.load().allow_insecure_key_storage
        assert not controller.settings.allow_insecure_key_storage
        assert dialog.openai_key_edit.text() == "staged-key"
        assert secrets.get_api_key("openai") is None
        again = controller._acquire_transcriber_runtime(controller.settings)
        try:
            assert again.transcriber._api_key == "fallback-key"
        finally:
            again.release()
    finally:
        controller.shutdown()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_opt_out_invalidates_a_runtime_built_across_a_previous_opt_in(
    tmp_path, monkeypatch, save_method
):
    _store, secrets, _hotkeys, controller, dialog = _storage_mode_session(
        tmp_path, monkeypatch, AppSettings(engine="groq"), _refusing_keyring()
    )

    def build_while_opted_in(settings, *, secret_store):
        # The worker has already looked at the cache. Deliver the Qt save
        # before the factory reads the key from the shared credential store.
        dialog.insecure_key_storage_checkbox.setChecked(True)
        getattr(dialog, save_method)()
        return create_transcriber(settings, secret_store=secret_store)

    try:
        with monkeypatch.context() as during_build:
            during_build.setattr(
                controller_module, "create_transcriber", build_while_opted_in
            )
            held = controller._acquire_transcriber_runtime(controller.settings)
            try:
                assert held.transcriber._api_key == "fallback-key"
            finally:
                held.release()
        dialog.insecure_key_storage_checkbox.setChecked(False)
        getattr(dialog, save_method)()

        assert not controller.settings.allow_insecure_key_storage
        assert not secrets.insecure_fallback_enabled
        with pytest.raises(TranscriptionError, match="Groq API key is missing"):
            controller._acquire_transcriber_runtime(controller.settings)
    finally:
        controller.shutdown()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_new_plaintext_key_is_written_only_after_the_opt_in_commits(
    tmp_path, monkeypatch, save_method
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    secrets = KeyringSecretStore(
        keyring_backend=_refusing_keyring(), legacy_service_names=()
    )

    class _SettingsWithRetry(_FakeSettingsStore):
        reject = True

        def save(self, settings):
            if self.reject:
                assert not secrets._insecure_path.exists()
                raise PermissionError("settings are read-only")
            super().save(settings)

    store = _SettingsWithRetry(AppSettings())
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    dialog.insecure_key_storage_checkbox.setChecked(True)
    field = dialog._provider_key_edits["groq"]
    field.setText("synthetic-key")
    emitted = []
    dialog.provider_keys_changed.connect(lambda providers: emitted.append(providers))

    getattr(dialog, save_method)()

    assert not secrets.insecure_fallback_enabled
    assert not secrets._insecure_path.exists()
    assert field.text() == "synthetic-key"
    assert emitted == []
    assert not store.load().has_groq_key

    store.reject = False
    getattr(dialog, save_method)()

    assert secrets.insecure_fallback_enabled
    assert secrets.get_api_key("groq") == "synthetic-key"
    assert field.text() == ""
    assert emitted == [["groq"]]
    assert store.load().allow_insecure_key_storage and store.load().has_groq_key
    assert not dialog.has_unsaved_changes()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_failed_plaintext_publish_after_opt_in_keeps_the_key_pending(
    tmp_path, monkeypatch, save_method
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    secrets = KeyringSecretStore(
        keyring_backend=_refusing_keyring(), legacy_service_names=()
    )
    secrets._write_insecure_store({"openai": "existing-fallback"})
    store = _FakeSettingsStore(AppSettings(discovered_models={"openai": ("old-list",)}))
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    history.save([_history_entry("first"), _history_entry("second")])
    dialog._history_store = history
    dialog.history_max_spin.setValue(1)
    dialog.azure_endpoint_edit.setText("https://example.invalid/speech")
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "question", lambda *_: QtWidgets.QMessageBox.Yes
    )
    dialog.insecure_key_storage_checkbox.setChecked(True)
    field = dialog._provider_key_edits["groq"]
    field.setText("synthetic-key")

    def refuse(_payload):
        assert store.load().allow_insecure_key_storage
        raise PermissionError("fallback file is locked")

    with monkeypatch.context() as locked:
        locked.setattr(secrets, "_write_insecure_store", refuse)
        getattr(dialog, save_method)()

    assert secrets.insecure_fallback_enabled
    assert secrets.get_api_key("groq") is None
    assert not store.load().has_groq_key
    assert secrets.get_api_key("openai") == "existing-fallback"
    assert store.load().has_openai_key
    assert "openai" not in store.load().discovered_models
    assert store.load().history_max_items == AppSettings().history_max_items
    assert store.load().azure_endpoint == AppSettings().azure_endpoint
    assert history.count() == 2
    assert field.text() == "synthetic-key"
    assert dialog.has_unsaved_changes()

    getattr(dialog, save_method)()

    assert secrets.get_api_key("groq") == "synthetic-key"
    assert store.load().azure_endpoint == "https://example.invalid/speech"
    assert history.count() == (1 if save_method == "_save" else 2)


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_unverified_secure_replacement_invalidates_even_if_opt_in_cannot_save(
    tmp_path, monkeypatch, save_method
):
    monkeypatch.setenv("APPDATA", str(tmp_path))

    class _UnverifiedKeyring:
        value = "old-key"
        readable = True

        def set_password(self, _service, _provider, value):
            self.value = value
            self.readable = False
            raise PermissionError("keyring lost access during replacement")

        def get_password(self, _service, provider):
            if provider != "groq":
                return None
            if not self.readable:
                raise PermissionError("keyring readback is unavailable")
            return self.value

    class _ReadOnlySettings(_FakeSettingsStore):
        def save(self, _settings):
            raise PermissionError("settings are read-only")

    backend = _UnverifiedKeyring()
    secrets = KeyringSecretStore(keyring_backend=backend, legacy_service_names=())
    store = _ReadOnlySettings(AppSettings())
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    dialog.insecure_key_storage_checkbox.setChecked(True)
    field = dialog._provider_key_edits["groq"]
    field.setText("new-key")
    emitted = []
    dialog.provider_keys_changed.connect(lambda providers: emitted.append(providers))

    getattr(dialog, save_method)()

    assert emitted == [["groq"]]
    assert backend.value == "new-key"
    assert not secrets._insecure_path.exists()
    assert not secrets.insecure_fallback_enabled
    assert field.text() == "new-key"


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_untouched_storage_checkbox_cannot_reenable_a_stale_plaintext_mode(
    tmp_path, monkeypatch, save_method
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(allow_insecure_key_storage=True))
    secrets = KeyringSecretStore(
        keyring_backend=_refusing_keyring(), legacy_service_names=()
    )
    secrets.set_insecure_fallback_enabled(True)
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    store.save(AppSettings(allow_insecure_key_storage=False))
    secrets.set_insecure_fallback_enabled(False)
    dialog._provider_key_edits["groq"].setText("synthetic-secret")

    getattr(dialog, save_method)()

    assert dialog.insecure_key_storage_checkbox.isChecked()
    assert dialog._provider_key_edits["groq"].text() == "synthetic-secret"
    assert "synthetic-secret" not in dialog.key_storage_status_label.text()
    assert "vault refused" in dialog.key_storage_status_label.text()
    assert not secrets.insecure_fallback_enabled
    assert not secrets._insecure_path.exists()
    assert not store.load().allow_insecure_key_storage
    _ = app


def test_main_save_preserves_a_model_list_fetched_with_new_plaintext_key(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    secrets = KeyringSecretStore(
        keyring_backend=_refusing_keyring(), legacy_service_names=()
    )
    dialog = SettingsDialog(
        settings_store=store, secret_store=secrets, app_logger=_FakeLogger()
    )
    dialog.insecure_key_storage_checkbox.setChecked(True)
    dialog._provider_key_edits["groq"].setText("synthetic-key")
    dialog._discovered_models["groq"] = ("new-model",)
    dialog._model_list_auth["groq"] = ("synthetic-key", "", "")

    dialog._save()

    assert secrets.insecure_fallback_enabled
    assert secrets.get_api_key("groq") == "synthetic-key"
    assert store.load().discovered_models["groq"] == ("new-model",)
    _ = app


def test_save_with_key_error_does_not_mutate_settings_history_or_emit_signal():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _FailingSecretStore(_FakeSecretStore):
        def set_api_key(self, provider: str, key: str) -> None:
            raise RuntimeError("credential manager unavailable")

    class _TrackingHistoryStore:
        def __init__(self):
            self.applied_limits: list[int] = []

        def count(self) -> int:
            return 0

        def load_for_edit(self) -> list[TranscriptHistoryEntry]:
            return []

        def recent_entries_with_count(self, _limit: int):
            return [], 0

        def apply_max_items(self, value: int) -> int:
            self.applied_limits.append(int(value))
            return 0

    settings_store = _FakeSettingsStore(AppSettings(history_max_items=500))
    dialog = SettingsDialog(
        settings_store=settings_store,
        secret_store=_FailingSecretStore(),
        app_logger=_FakeLogger(),
    )
    history = _TrackingHistoryStore()
    dialog._history_store = history
    dialog.history_max_spin.setValue(100)
    dialog.keep_clipboard_checkbox.setChecked(
        not dialog.keep_clipboard_checkbox.isChecked()
    )
    dialog.openai_key_edit.setText("new-key")
    emitted: list[bool] = []
    dialog.settings_changed.connect(lambda: emitted.append(True))

    dialog._save()

    assert settings_store.saved is None
    assert history.applied_limits == []
    assert emitted == []
    assert "Could not store" in dialog.key_storage_status_label.text()
    _ = app


def test_partial_key_save_error_invalidates_cached_transcribers():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _PartiallyFailingSecretStore(_FakeSecretStore):
        def delete_api_key(self, provider: str) -> None:
            if provider == "groq":
                raise RuntimeError("delete blocked")
            super().delete_api_key(provider)

    secrets = _PartiallyFailingSecretStore()
    secrets._values["groq"] = "stored-key"
    settings_store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=settings_store,
        secret_store=secrets,
        app_logger=_FakeLogger(),
    )
    dialog.openai_key_edit.setText("new-openai-key")
    dialog._mark_provider_key_for_clear("groq")
    emitted: list[bool] = []
    dialog.settings_changed.connect(lambda: emitted.append(True))

    dialog._save()

    assert secrets.get_api_key("openai") == "new-openai-key"
    assert secrets.get_api_key("groq") == "stored-key"
    assert settings_store.saved is None
    assert emitted == [True]
    assert "Could not store" in dialog.key_storage_status_label.text()
    _ = app


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
@pytest.mark.parametrize("operation", ["replace", "delete"])
def test_single_partial_credential_change_invalidates_runtime_and_model_list(
    save_method, operation
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _PartialSecretStore(_FakeSecretStore):
        def set_api_key(self, provider: str, key: str) -> None:
            super().set_api_key(provider, key)
            raise PartialCredentialChangeError("fallback cleanup blocked")

        def delete_api_key(self, provider: str) -> None:
            del self._values[provider]
            raise PartialCredentialChangeError("fallback cleanup blocked")

    secrets = _PartialSecretStore("groq")
    settings_store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=settings_store,
        secret_store=secrets,
        app_logger=_FakeLogger(),
    )
    if operation == "replace":
        dialog._provider_key_edits["groq"].setText("new-key")
    else:
        dialog._mark_provider_key_for_clear("groq")
    emitted = []
    dialog.provider_keys_changed.connect(lambda providers: emitted.append(providers))
    dialog.settings_changed.connect(lambda: emitted.append("settings"))

    getattr(dialog, save_method)()

    assert emitted == [["groq"], "settings"]
    assert settings_store.saved is None
    assert "groq" in dialog._pending_model_list_key_changes
    assert "fallback cleanup blocked" in dialog.key_storage_status_label.text()
    if operation == "replace":
        assert dialog._provider_key_edits["groq"].text() == "new-key"
    else:
        assert "groq" in dialog._provider_pending_clear
    _ = app


def test_settings_save_failure_does_not_trim_history_or_emit_signal():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _FailingSettingsStore(_FakeSettingsStore):
        def save(self, settings: AppSettings) -> None:
            raise OSError("settings path is read-only")

    class _TrackingHistoryStore:
        applied_limits: list[int] = []

        def count(self) -> int:
            return 0

        def load_for_edit(self) -> list[TranscriptHistoryEntry]:
            return []

        def recent_entries_with_count(self, _limit: int):
            return [], 0

        def apply_max_items(self, value: int) -> int:
            self.applied_limits.append(value)
            return 0

    history = _TrackingHistoryStore()
    dialog = SettingsDialog(
        settings_store=_FailingSettingsStore(AppSettings(history_max_items=500)),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history
    dialog.history_max_spin.setValue(100)
    emitted: list[bool] = []
    dialog.settings_changed.connect(lambda: emitted.append(True))

    dialog._save()

    assert history.applied_limits == []
    assert emitted == []
    assert "Failed to save settings" in dialog._save_status_label.text()
    _ = app


def test_history_cleanup_failure_keeps_saved_settings_and_reports_error():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _FailingHistoryStore:
        def count(self) -> int:
            return 0

        def load_for_edit(self) -> list[TranscriptHistoryEntry]:
            return []

        def recent_entries_with_count(self, _limit: int):
            return [], 0

        def apply_max_items(self, _value: int) -> int:
            raise OSError("history file is locked")

    settings_store = _FakeSettingsStore(AppSettings(history_max_items=500))
    dialog = SettingsDialog(
        settings_store=settings_store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = _FailingHistoryStore()
    dialog.history_max_spin.setValue(100)
    emitted: list[bool] = []
    dialog.settings_changed.connect(lambda: emitted.append(True))

    dialog._save()

    assert settings_store.saved is not None
    assert settings_store.saved.history_max_items == 100
    assert dialog._loaded_settings.history_max_items == 100
    assert emitted == [True]
    assert "history cleanup failed" in dialog._save_status_label.text()
    _ = app


@pytest.mark.parametrize("clicked_cancel", [False, True])
def test_settings_shutdown_reaps_child_and_only_cancel_erases_partials(
    monkeypatch, tmp_path, clicked_cancel
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    model = "large-v3"
    partial = (
        tmp_path / "models--Systran--faster-whisper-large-v3" / "model.bin.ms-part"
    )
    partial.parent.mkdir()
    partial.write_bytes(b"saved prefix")
    staged = (
        partial.parent
        / "snapshots"
        / "stt-test"
        / ".cache"
        / "stt-pinned"
        / "model.bin"
    )
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"finished staged model")
    started = threading.Event()
    processes = []

    monkeypatch.setattr(
        local_model_download,
        "model_download_command",
        lambda *_: [sys.executable, "-c", "import time; time.sleep(60)"],
    )

    def start_worker(*args):
        process = local_model_download.start_model_download_process(*args)
        processes.append(process)
        started.set()
        return process

    monkeypatch.setattr(
        settings_dialog_module, "start_model_download_process", start_worker
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(model_dir=str(tmp_path))),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    class _JoinableThread:
        def __init__(self):
            self.join_timeouts = []

        def join(self, timeout=None):
            self.join_timeouts.append(timeout)

    benchmark_thread = _JoinableThread()
    benchmark_cancel_event = threading.Event()
    dialog._active_benchmark_thread = benchmark_thread
    dialog._benchmark_cancel_event = benchmark_cancel_event

    dialog._start_local_model_download([model])
    download_thread = dialog._active_local_model_download_thread
    assert download_thread is not None
    try:
        assert started.wait(timeout=15.0)
        if clicked_cancel:
            dialog._cancel_local_model_downloads()
        dialog.shutdown()
        dialog.shutdown()
        assert not download_thread.is_alive()
        assert processes[0].poll() is not None
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5.0)
        download_thread.join(timeout=15.0)

    assert benchmark_cancel_event.is_set()
    assert benchmark_thread.join_timeouts == [2.5]
    if clicked_cancel:
        assert not partial.exists()
        assert not staged.exists()
    else:
        assert partial.read_bytes() == b"saved prefix"
        assert staged.read_bytes() == b"finished staged model"
    _ = app


def test_benchmark_history_click_shows_and_double_click_opens_the_entry(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    case = BenchmarkCase(
        model="large-v3",
        device="auto",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.2,
        runs=[
            BenchmarkRun(
                run_index=1,
                seconds=1.0,
                audio_duration_seconds=2.0,
                real_time_factor=0.5,
                transcript_chars=8,
                transcript_words=2,
                detected_language="en",
                language_probability=0.9,
            )
        ],
    )
    entry = BenchmarkHistoryEntry.new(
        status="completed",
        summary="Benchmark summary:\nsmall",
        options=BenchmarkOptions(
            audio_path="C:/sample.wav",
            audio_name="sample.wav",
            model_names=["large-v3"],
            device="auto",
            compute_type="int8",
            webgpu_devices=["auto"],
            runs=1,
            beam_size=5,
            language="auto",
            vad_filter=False,
            warmup=False,
            threads=0,
        ),
        cases=[case],
    )
    benchmark_store = BenchmarkHistoryStore(path=tmp_path / "benchmark_history.json")
    benchmark_store.save([entry])

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._benchmark_history_store = benchmark_store
    dialog._refresh_benchmark_history_list()
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    app.processEvents()

    # History and results live directly in the tab, so showing a history
    # entry works without opening the "Run Benchmark" window: a click
    # selects it, and a double-click opens its window.
    table = dialog.benchmark_history_list
    rect = table.visualItemRect(table.item(0))
    QtTest.QTest.mouseClick(table.viewport(), QtCore.Qt.LeftButton, pos=rect.center())
    app.processEvents()

    assert dialog.benchmark_results_table.rowCount() == 1
    # Column 0 is the run order; the model name moved one column right.
    assert dialog.benchmark_results_table.item(0, 1).text() == "large-v3"
    assert dialog.benchmark_summary_text.toPlainText() == entry.summary
    main_sizes = dialog.benchmark_main_splitter.sizes()
    assert main_sizes[1] > main_sizes[0]
    assert dialog._benchmark_result_windows == {}

    # The second half of a real double-click: Windows delivers press,
    # release, then a press Qt turns into a double-click. `mouseDClick` alone
    # on an unselected row delivered only the press (measured 2026-12-08:
    # `pressed` and no `doubleClicked`), so the first click is its own call.
    # Measured again: showing the run may have moved the row.
    rect = table.visualItemRect(table.item(0))
    QtTest.QTest.mouseDClick(table.viewport(), QtCore.Qt.LeftButton, pos=rect.center())
    app.processEvents()

    assert list(dialog._benchmark_result_windows) == [entry.identity_key()]
    dialog._close_all_benchmark_results_windows()
    dialog.hide()
    _ = app


def test_benchmark_audio_picker_starts_in_recordings_dir(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    recordings_path = tmp_path / "recordings"
    captured: dict[str, str] = {}

    def fake_get_open_file_name(parent, title, directory, file_filter):
        captured["directory"] = directory
        return "", ""

    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        fake_get_open_file_name,
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(
            AppSettings(recordings_dir=str(recordings_path))
        ),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    dialog._choose_benchmark_audio_file()

    assert captured["directory"] == str(recordings_path)
    assert recordings_path.is_dir()
    _ = app


@pytest.mark.parametrize("archiving", [True, False])
def test_import_audio_picker_starts_in_recordings_dir(tmp_path, monkeypatch, archiving):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    archive = tmp_path / "archive"
    local = tmp_path / "recordings"
    monkeypatch.setattr(
        "stt_app.settings_dialog_import.default_recordings_dir", lambda: local
    )
    recordings_path = archive if archiving else local

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(
            AppSettings(recordings_dir=str(archive), save_all_recordings=archiving)
        ),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    dialog._choose_import_file()

    assert dialog._import_file_dialog is not None
    assert Path(dialog._import_file_dialog.directory().absolutePath()) == (
        recordings_path
    )
    assert dialog._import_file_dialog.testOption(
        QtWidgets.QFileDialog.DontUseNativeDialog
    )
    assert dialog._import_file_dialog.isModal() is False
    assert dialog._import_file_dialog.width() >= 720
    assert dialog._import_file_dialog.height() >= 500
    assert recordings_path.is_dir()
    assert archive.exists() == archiving
    dialog._on_import_file_dialog_finished(0)
    _ = app


def test_switching_to_history_refreshes_automatically(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    refresh_calls: list[bool] = []
    monkeypatch.setattr(
        dialog,
        "_refresh_history_list",
        lambda force=False: refresh_calls.append(bool(force)),
    )

    dialog.tabs.setCurrentIndex(dialog._history_tab_index)
    app.processEvents()

    assert refresh_calls == [True]
    _ = app


def test_activating_settings_history_refreshes_automatically(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._history_tab_index)
    refresh_calls: list[bool] = []
    monkeypatch.setattr(dialog, "isActiveWindow", lambda: True)
    monkeypatch.setattr(
        dialog,
        "_refresh_history_list",
        lambda force=False: refresh_calls.append(bool(force)),
    )

    dialog.changeEvent(QtCore.QEvent(QtCore.QEvent.ActivationChange))

    assert refresh_calls == [True]
    _ = app


def test_open_recordings_dir_refreshes_global_hotkeys(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    recordings_path = tmp_path / "recordings"

    class FakeController:
        def __init__(self):
            self.refresh_calls = 0

        def refresh_hotkey_registration(self):
            self.refresh_calls += 1

    controller = FakeController()
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(
            AppSettings(recordings_dir=str(recordings_path))
        ),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=controller,
    )
    opened = []
    monkeypatch.setattr(
        QtGui.QDesktopServices,
        "openUrl",
        lambda url: opened.append(url.toLocalFile()) or True,
    )
    monkeypatch.setattr(
        QtCore.QTimer,
        "singleShot",
        lambda _delay, callback: callback(),
    )

    dialog._open_recordings_dir()

    assert [Path(path) for path in opened] == [recordings_path]
    assert recordings_path.is_dir()
    assert controller.refresh_calls == 1
    _ = app


def test_settings_can_edit_a_blocked_default_recordings_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    store = SettingsStore()
    archive = store.path.parent / "recordings"
    archive.write_bytes(b"not a directory")
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    warnings = []
    monkeypatch.setattr(
        settings_dialog_import_module,
        "styled_message_box",
        lambda **kwargs: SimpleNamespace(exec=lambda: warnings.append(kwargs["text"])),
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getExistingDirectory",
        lambda *_args: str(replacement),
    )

    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    try:
        assert str(archive) in dialog.recordings_dir_edit.placeholderText()
        assert dialog._recordings_dir_compare_value("") == str(archive)
        dialog.recordings_open_button.click()
        assert len(warnings) == 1 and str(archive) in warnings[0]
        assert dialog._recordings_file_dialog_dir() == str(archive.parent)

        dialog.recordings_dir_browse.click()
        assert dialog.recordings_dir_edit.text() == str(replacement)
        dialog._save()
        assert store.load().recordings_dir == str(replacement)
        assert archive.read_bytes() == b"not a directory"
    finally:
        dialog.shutdown()
        dialog.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def test_import_folder_lookup_failure_is_visible_and_still_allows_browsing(monkeypatch):
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    warnings = []

    def blocked():
        raise PermissionError("locked local profile")

    monkeypatch.setattr(
        settings_dialog_import_module, "default_recordings_dir", blocked
    )
    monkeypatch.setattr(
        settings_dialog_import_module,
        "styled_message_box",
        lambda **kwargs: SimpleNamespace(exec=lambda: warnings.append(kwargs["text"])),
    )
    dialog.import_open_recordings_button.click()
    assert len(warnings) == 1 and "locked local profile" in warnings[0]
    assert dialog._import_file_dialog_dir() == ""


def test_import_audio_picker_reuses_selected_file_directory(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    selected_dir = tmp_path / "selected"
    selected_dir.mkdir()
    selected_path = selected_dir / "sample.wav"
    selected_path.write_bytes(b"RIFF")

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._set_selected_import_file(str(selected_path))

    dialog._choose_import_file()

    assert dialog._import_file_dialog is not None
    assert Path(dialog._import_file_dialog.directory().absolutePath()) == selected_dir
    dialog._on_import_file_dialog_finished(0)
    _ = app


def test_clear_benchmark_results_preserves_current_dialog_size():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    initial_size = dialog.size()
    expanded_size = QtCore.QSize(
        initial_size.width() + 180,
        initial_size.height() + 140,
    )
    dialog.resize(expanded_size)
    app.processEvents()
    # What the screen granted, not what was asked for: the window manager
    # clamps a top-level window to the available area (1028x749 for this
    # request on the 1024x768 CI runner), and the property under test is that
    # clearing keeps the size the dialog has.
    sized = dialog.size()
    assert sized != initial_size
    dialog.benchmark_results_table.setRowCount(1)
    for column in range(dialog.benchmark_results_table.columnCount()):
        dialog.benchmark_results_table.setItem(
            0,
            column,
            QtWidgets.QTableWidgetItem(f"value-{column}"),
        )
    dialog.benchmark_summary_text.setPlainText("Benchmark summary:\nsmall")
    dialog._set_benchmark_status("Benchmark finished.", "#1b5e20")

    dialog._clear_benchmark_results()
    app.processEvents()

    assert dialog.size() == sized
    assert dialog.benchmark_results_table.rowCount() == 0
    assert dialog.benchmark_summary_text.toPlainText() == ""
    assert dialog.benchmark_status_label.text() == ""
    _ = app


def test_benchmark_tab_is_last():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.tabs.tabText(dialog.tabs.count() - 1) == "Benchmark"
    _ = app


def test_settings_dialog_scans_local_models_once_after_local_tab_is_selected(
    monkeypatch,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    calls: list[str] = []
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda model_dir="": calls.append(model_dir) or ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    store = _FakeSettingsStore(AppSettings(model_dir="/tmp/models"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert calls == []
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)
    assert calls == ["/tmp/models"]
    assert "large-v3" in dialog.local_models_label.text()
    _ = app


def test_settings_dialog_defers_local_model_scan_until_tab_event_loop(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    calls: list[str] = []
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda model_dir="": calls.append(model_dir) or ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    store = _FakeSettingsStore(AppSettings(model_dir="/tmp/models"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert calls == []
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    assert calls == []
    _wait_for_the_deferred_local_refresh(dialog)
    assert calls == ["/tmp/models"]
    _ = app


def test_settings_dialog_uses_session_cached_models_without_rescan(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    calls: list[str] = []
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE["/tmp/models"] = ["large-v3"]
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.add("/tmp/models")

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda model_dir="": calls.append(model_dir) or ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    store = _FakeSettingsStore(AppSettings(model_dir="/tmp/models"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert "large-v3" in dialog.local_models_label.text()
    assert calls == []
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    # An absence test: the cached inventory is trusted, so nothing may scan. A
    # condition to wait for would end at once, so the fixed 250 ms stays; it
    # is longer than the deferred-refresh timer a stray scan would use.
    QtTest.QTest.qWait(250)
    assert calls == []
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.clear()
    _ = app


def test_settings_dialog_uses_persistent_cache_before_auto_rescan(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    calls: list[str] = []
    inventory_store = _FakeLocalModelInventoryStore({"/tmp/models": ["large-v3-turbo"]})

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda model_dir="": calls.append(model_dir) or ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(model_dir="/tmp/models")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        local_model_inventory_store=inventory_store,
    )

    assert calls == []
    assert "large-v3-turbo" in dialog.local_models_label.text()
    assert dialog.local_models_list.count() > 0
    assert "last known local models" in dialog.local_models_scan_status_label.text()

    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)

    assert calls == ["/tmp/models"]
    assert "large-v3" in dialog.local_models_label.text()
    assert inventory_store.values["/tmp/models"] == ["large-v3"]
    assert dialog.local_models_scan_status_label.text() == ""
    _ = app


def test_manual_refresh_updates_persistent_local_model_cache(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    calls: list[str] = []
    inventory_store = _FakeLocalModelInventoryStore({"/tmp/models": ["large-v3-turbo"]})

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda model_dir="": calls.append(model_dir) or ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(model_dir="/tmp/models")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        local_model_inventory_store=inventory_store,
    )

    assert "large-v3-turbo" in dialog.local_models_label.text()
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)
    assert calls == ["/tmp/models"]
    calls.clear()

    dialog._refresh_local_model_views(force=True)
    _wait_for_the_deferred_local_refresh(dialog)

    assert calls == ["/tmp/models"]
    assert "large-v3" in dialog.local_models_label.text()
    assert inventory_store.values["/tmp/models"] == ["large-v3"]
    assert dialog.local_models_scan_status_label.text() == ""
    _ = app


def test_settings_dialog_treats_empty_persistent_cache_as_valid(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _IdleThread,
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(model_dir="/tmp/empty-models")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        local_model_inventory_store=_FakeLocalModelInventoryStore(
            {"/tmp/empty-models": []}
        ),
    )

    assert "No local models found" in dialog.local_models_label.text()
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_the_deferred_local_refresh(dialog, scan_finishes=False)

    assert (
        "Showing the last known local models"
        in dialog.local_models_scan_status_label.text()
    )
    _ = app


def test_soft_local_model_refresh_keeps_lists_enabled(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE[""] = ["large-v3"]

    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _IdleThread,
    )

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_the_deferred_local_refresh(dialog, scan_finishes=False)

    assert dialog.local_models_list.isEnabled() is True
    assert dialog.refresh_local_models_button.isEnabled() is True
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    _ = app


def test_the_local_row_says_what_each_onnx_runtime_row_can_do():
    """The inventory row is the only place the Local tab says what a model
    is, and a row that names neither the runtime nor "batch only" reads like
    a model that streams."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._refresh_local_models_list(["granite-5.0-470m-turboctc-multi"])

    rows = {
        str(
            dialog.local_models_list.item(index).data(QtCore.Qt.UserRole) or ""
        ): dialog.local_models_list.item(index).text()
        for index in range(dialog.local_models_list.count())
    }

    assert rows["granite-5.0-470m-turboctc-multi"].endswith(
        " - Downloaded, ONNX Runtime INT8 CTC, CPU, batch only"
    )
    # One rule for every ONNX runtime: the two onnx-asr rows used to end at
    # "Not downloaded", as if they could stream like the Whisper sizes.
    assert rows["parakeet-tdt-0.6b-v3"].endswith(
        " - Not downloaded, onnx-asr INT8 TDT, CPU, batch only"
    )
    assert rows["fluid-speech-pro"].endswith(
        " - Not downloaded, onnx-asr INT8 TDT, CPU, batch only"
    )
    assert rows["cohere-transcribe-03-2026"].endswith(
        " - Not downloaded, ONNX/WebGPU q4, batch only"
    )
    assert rows["nemotron-3.5-asr-streaming-0.6b-int4"].endswith(
        " - Not downloaded, ORT GenAI INT4, 560 ms streaming, batch and true streaming"
    )
    # The faster-whisper sizes stream and carry no runtime label.
    assert rows["large-v3"].endswith(" - Not downloaded")
    _ = app


def test_every_local_row_carries_its_whole_text_as_a_tooltip():
    """The list elides a row that is wider than its viewport, and two are at
    the dialog's default width: measured on 2026-09-19 at 860 px, the Granite
    Speech 5.0 row needs 810 px and the Nemotron row 809 of the 788 px the
    viewport has, so the end of the row -- the part that says what the model
    can do -- was cut off with nowhere to read it."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._refresh_local_models_list(["large-v3"])

    assert dialog.local_models_list.count() > 0
    for index in range(dialog.local_models_list.count()):
        item = dialog.local_models_list.item(index)
        assert item.toolTip() == item.text()
    _ = app


def test_local_model_refresh_preserves_current_selection_and_scroll():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    row_height = dialog._compact_list_item_size(dialog.local_models_list).height()
    dialog.local_models_list.setFixedHeight(row_height * 4)
    dialog._refresh_local_models_list(["large-v3"])
    dialog.show()
    app.processEvents()

    target_item = dialog.local_models_list.item(dialog.local_models_list.count() - 2)
    target_model = str(target_item.data(QtCore.Qt.UserRole) or "")
    target_item.setSelected(True)
    dialog.local_models_list.setCurrentItem(
        target_item,
        QtCore.QItemSelectionModel.NoUpdate,
    )
    scroll_bar = dialog.local_models_list.verticalScrollBar()
    scroll_bar.setValue(scroll_bar.maximum())
    scroll_before = scroll_bar.value()

    dialog._refresh_local_models_list(["large-v3"])

    restored_items = [
        dialog.local_models_list.item(index)
        for index in range(dialog.local_models_list.count())
        if str(dialog.local_models_list.item(index).data(QtCore.Qt.UserRole) or "")
        == target_model
    ]
    assert len(restored_items) == 1
    assert restored_items[0].isSelected() is True
    assert dialog.local_models_list.currentItem() is restored_items[0]
    if scroll_before > 0:
        assert dialog.local_models_list.verticalScrollBar().value() == scroll_before
    _ = app


def test_model_dir_change_triggers_single_rescan(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    calls: list[str] = []

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda model_dir="": calls.append(model_dir) or ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _ImmediateThread,
    )

    store = _FakeSettingsStore(AppSettings(model_dir=""))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_the_deferred_local_refresh(dialog)
    calls.clear()

    dialog.model_dir_edit.setText("/tmp/other-models")
    _wait_for_the_deferred_local_refresh(dialog)

    assert calls == ["/tmp/other-models"]
    _ = app


def test_benchmark_controls_explain_their_options():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert "fastest" in dialog.benchmark_compute_type_combo.toolTip()
    # Nemotron is measured on these targets too, so the tooltip must name it,
    # and it names the Granite generations that can use a GPU: "Granite" alone
    # would take in Granite Speech 5.0, which always runs on the CPU.
    device_tooltip = dialog.benchmark_webgpu_device_combo.toolTip()
    assert "Cohere, Granite 5.0 2B and Nemotron" in device_tooltip
    assert "Granite Speech 5.0" not in device_tooltip
    assert "reduce noise" in dialog.benchmark_runs_spin.toolTip()
    assert (
        "Beam size controls decoding breadth"
        in dialog.benchmark_beam_size_spin.toolTip()
    )
    language_tooltip = dialog.benchmark_language_combo.toolTip()
    assert "unknown or mixed audio" in language_tooltip
    assert "Cohere uses German with Auto" in language_tooltip
    assert "Auto-only models ignore a fixed hint" in language_tooltip
    assert "first-run caches" in dialog.benchmark_warmup_checkbox.toolTip()
    vad_tooltip = dialog.benchmark_vad_checkbox.toolTip()
    assert "skips audio without speech where supported" in vad_tooltip
    assert "changing the benchmark workload" in vad_tooltip
    _ = app


def test_closed_combo_does_not_change_selection_on_mouse_wheel():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(engine="local"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    combo = dialog.engine_combo
    combo.clearFocus()
    initial_index = combo.currentIndex()
    _send_wheel_event(combo)

    assert combo.currentIndex() == initial_index
    _ = app


def test_focused_combo_still_ignores_mouse_wheel_until_popup_is_open():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(engine="local"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    combo = dialog.engine_combo
    combo.setFocus()
    initial_index = combo.currentIndex()
    _send_wheel_event(combo)

    assert combo.currentIndex() == initial_index
    _ = app


def test_focused_spin_box_ignores_mouse_wheel():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    spin_box = dialog.recordings_max_spin
    spin_box.setFocus()
    initial_value = spin_box.value()

    _send_wheel_event(spin_box)

    assert spin_box.value() == initial_value
    _ = app


def test_focused_double_spin_box_ignores_mouse_wheel():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()

    spin_box = dialog.vad_threshold_spin
    spin_box.setFocus()
    initial_value = spin_box.value()

    _send_wheel_event(spin_box)

    assert spin_box.value() == initial_value
    _ = app


def test_remote_provider_rows_limit_key_and_badge_growth():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.assemblyai_key_edit.maximumWidth() == 16777215
    expected_width = dialog._provider_status_badge_width()
    assert dialog._provider_status_labels["assemblyai"].maximumWidth() == expected_width
    assert dialog._provider_status_labels["assemblyai"].minimumWidth() == expected_width
    _ = app


def test_import_model_selector_tracks_selected_import_engine():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(
        AppSettings(
            engine="local",
            model_size="large-v3",
            openai_model="gpt-transcribe",
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.import_model_combo.currentData() == "large-v3"

    openai_idx = dialog.import_engine_combo.findData("openai")
    dialog.import_engine_combo.setCurrentIndex(openai_idx)

    # The engine's whole roster, in its order: written as the constant rather
    # than restated, so adding a model cannot leave this test pinning an old
    # list that still passes.
    assert _combo_data(dialog.import_model_combo) == list(OPENAI_MODELS)
    assert dialog.import_model_combo.currentData() == "gpt-transcribe"
    _ = app


def test_import_language_selection_is_independent_from_general_settings(
    monkeypatch,
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(settings_dialog_module.threading, "Thread", _ImmediateThread)

    class _Controller:
        def __init__(self):
            self.received_language = ""

        def transcribe_audio_file(
            self,
            _path: str,
            settings_override=None,
            progress_callback=None,
        ):
            self.received_language = settings_override.language_mode
            return True, "imported text"

    controller = _Controller()
    dialog = SettingsDialog(
        # The import tab inherits the main model, and the default one
        # (Parakeet) offers only automatic detection -- so an explicit
        # language is only selectable with a model that has languages.
        settings_store=_FakeSettingsStore(
            AppSettings(language_mode="de", model_size="large-v3")
        ),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=controller,
    )
    english_index = dialog.import_language_combo.findData("en")
    dialog.import_language_combo.setCurrentIndex(english_index)
    import_path = tmp_path / "audio.wav"
    import_path.write_bytes(b"RIFF")
    dialog._set_selected_import_file(str(import_path))

    dialog._transcribe_selected_import_file()

    assert controller.received_language == "en"
    assert dialog.language_combo.currentData() == "de"
    _ = app


def test_import_language_options_follow_import_model_constraints():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(
            AppSettings(language_mode="de", model_size="large-v3")
        ),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    auto_only_model_index = dialog.import_model_combo.findData(
        "granite-5.0-470m-turboctc-multi"
    )

    dialog.import_model_combo.setCurrentIndex(auto_only_model_index)

    assert _combo_data(dialog.import_language_combo) == ["auto"]
    assert dialog.import_language_combo.currentData() == "auto"
    assert dialog.language_combo.currentData() == "de"
    _ = app


def _import_dialog_with_a_failed_last_recording(language: str, **settings):
    """An Import tab opened over a failed last recording made in `language`
    ("" for a state that stores none), on the faster-whisper model `large-v3`."""
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(
            AppSettings(language_mode="de", model_size="large-v3", **settings)
        ),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    store = LastRecordingStore()
    store.save_recording(b"RIFF", keep_after_success=False, language_mode=language)
    store.mark_failed("provider down")
    return dialog


def test_use_last_recording_preselects_the_language_it_was_made_in():
    """Owner decision 2026-10-17: correcting a wrong language is "open Import,
    change the language, transcribe", so the tab starts from the recording's
    own language instead of the Transcription tab's."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _import_dialog_with_a_failed_last_recording("fr")
    assert dialog.import_language_combo.currentData() == "de"

    assert dialog._select_last_recording_file() is True

    assert dialog.import_language_combo.currentData() == "fr"
    assert dialog.language_combo.currentData() == "de"
    assert "French" in dialog.import_result_label.text()
    _ = app


def test_use_last_recording_keeps_the_choice_when_the_model_lacks_its_language():
    """The TurboCTC import model offers Auto only (it detects the language):
    the recorded German is not selectable there, so the tab's choice stands
    and says why."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _import_dialog_with_a_failed_last_recording("de")
    dialog.import_model_combo.setCurrentIndex(
        dialog.import_model_combo.findData("granite-5.0-470m-turboctc-multi")
    )
    assert dialog.import_language_combo.currentData() == "auto"

    assert dialog._select_last_recording_file() is True

    assert dialog.import_language_combo.currentData() == "auto"
    assert "German" in dialog.import_result_label.text()
    assert "not offered" in dialog.import_result_label.text()
    _ = app


def test_use_last_recording_without_a_stored_language_changes_nothing():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _import_dialog_with_a_failed_last_recording("")

    assert dialog._select_last_recording_file() is True

    assert dialog.import_language_combo.currentData() == "de"
    assert "language" not in dialog.import_result_label.text().lower()
    _ = app


def test_use_last_recording_never_overrides_a_language_picked_on_the_tab():
    """The user changed the language on this tab in this visit; a later click
    on "Use last recording" must not take it back. Reopening the dialog starts
    a new visit."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _import_dialog_with_a_failed_last_recording("fr")
    dialog.import_language_combo.setCurrentIndex(
        dialog.import_language_combo.findData("en")
    )

    assert dialog._select_last_recording_file() is True

    assert dialog.import_language_combo.currentData() == "en"
    assert "French" not in dialog.import_result_label.text()

    dialog.reload_from_store()
    assert dialog.import_language_combo.currentData() == "de"

    assert dialog._select_last_recording_file() is True

    assert dialog.import_language_combo.currentData() == "fr"
    _ = app


def test_a_preselected_language_can_still_be_changed_and_is_then_the_users():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _import_dialog_with_a_failed_last_recording("fr")
    dialog._select_last_recording_file()
    assert dialog.import_language_combo.currentData() == "fr"

    dialog.import_language_combo.setCurrentIndex(
        dialog.import_language_combo.findData("es")
    )
    dialog._select_last_recording_file()

    assert dialog.import_language_combo.currentData() == "es"
    _ = app


def test_settings_combos_keep_native_arrow_rendering():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert type(dialog.language_combo).paintEvent is QtWidgets.QComboBox.paintEvent
    assert "QComboBox::drop-down" not in dialog.styleSheet()
    assert "QComboBox::down-arrow" not in dialog.styleSheet()
    _ = app


def test_local_model_lists_use_compact_item_spacing():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.local_models_list.uniformItemSizes() is True
    assert dialog.local_models_list.spacing() == 0
    assert "padding: 0px 4px" in dialog.local_models_list.styleSheet()
    assert dialog.benchmark_models_list.sizeAdjustPolicy() == (
        QtWidgets.QAbstractScrollArea.AdjustToContents
    )
    _ = app


def test_settings_dialog_logs_local_tab_timing(caplog, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE[""] = ["large-v3"]

    monkeypatch.setattr(
        "stt_app.settings_dialog.threading.Thread",
        _IdleThread,
    )
    caplog.set_level(logging.INFO, logger="stt_app")

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    app.processEvents()
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_qt(
        lambda: any(
            "settings_timing event=tab_paint" in record.getMessage()
            and "tab=Models" in record.getMessage()
            for record in caplog.records
        ),
        "The Models tab did not emit its paint timing.",
    )

    messages = [record.getMessage() for record in caplog.records]
    # The timing log names the tab by its visible title, which is "Models"
    # since the rename; the attribute is still `_local_tab_index`.
    assert any(
        "settings_timing event=tab_change" in message and "tab=Models" in message
        for message in messages
    )
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    _ = app


@pytest.mark.pixel_exact
def test_settings_dialog_show_respects_screen_bounds_and_remote_tab_width():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    dialog.show()
    app.processEvents()
    remote_index = next(
        index
        for index in range(dialog.tabs.count())
        if dialog.tabs.tabText(index) == "Providers"
    )
    dialog.tabs.setCurrentIndex(remote_index)
    app.processEvents()
    remote_tab = dialog.tabs.currentWidget()

    available_width = dialog._available_dialog_size().width()
    expected_width = min(
        settings_dialog_module._DEFAULT_SETTINGS_DIALOG_SIZE.width(),
        available_width,
    )
    assert dialog.width() >= expected_width
    preferred_width = dialog._preferred_dialog_size().width()
    if available_width >= preferred_width:
        assert remote_tab.horizontalScrollBar().maximum() == 0
    else:
        # On a very small or strongly scaled screen, preserve readable field
        # widths and expose horizontal scrolling instead of growing off-screen.
        assert dialog.width() == available_width
    _ = app


def _models_tab_dialog(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE[""] = [
        "large-v3-turbo",
        "large-v3",
    ]
    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _IdleThread)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.show()
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    app.processEvents()
    return app, dialog


def _settle(app) -> None:
    for _ in range(4):
        app.processEvents()


@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
@pytest.mark.parametrize("maximized", [False, True])
def test_bulk_download_success_fits_the_terminal_label(
    monkeypatch, point_size, maximized
):
    from test_settings_dialog_general_ux import _AppFont

    with _AppFont(point_size):
        app, dialog = _models_tab_dialog(monkeypatch)
        try:
            if maximized:
                dialog.showMaximized()
            else:
                dialog.resize(dialog.minimumSize())
            _settle(app)
            buttons = (
                dialog.refresh_local_models_button,
                dialog.download_selected_models_button,
                dialog.cancel_model_downloads_button,
                dialog.delete_selected_model_button,
            )
            before = [button.mapTo(dialog, QtCore.QPoint(0, 0)) for button in buttons]
            page = dialog.tabs.currentWidget()
            page_width = page.viewport().width()
            summary = "Downloaded: " + ", ".join(
                f"{model} (from modelscope.ai)" for model in VALID_MODEL_SIZES
            )
            dialog._on_local_model_download_finished(
                dialog._local_model_download_worker_token, True, summary
            )
            _settle(app)
            label = dialog.local_models_action_label
            needed = label.heightForWidth(label.width())
            assert label.height() >= needed, (dialog.width(), label.height(), needed)
            assert label.toolTip() == summary
            after = [button.mapTo(dialog, QtCore.QPoint(0, 0)) for button in buttons]
            # A window too short for the label's lines (the CI runner's
            # maximized 1028x749) gets the page's vertical scroll bar with
            # them. The row then loses the bar's width, and the one
            # right-aligned button shows it; nothing else may move.
            bar = page_width - page.viewport().width()
            assert after[:-1] == before[:-1]
            assert after[-1] == before[-1] - QtCore.QPoint(bar, 0)
        finally:
            dialog.close()
            app.processEvents()


def test_local_models_box_is_no_taller_than_its_content(monkeypatch):
    """Owner, 2026-11-24: the "Local Models" group had empty space under its
    buttons because it took all the page's spare height and held room for a
    status line, a progress bar and a queue line nobody was showing. With room
    to spare the list takes every row and the group stops there; the list can
    also give rows up (a fixed-height list could not), and the group's cap is
    what keeps it from growing beyond its content."""
    app, dialog = _models_tab_dialog(monkeypatch)
    try:
        box = dialog.local_models_box
        listing = dialog.local_models_list
        content = dialog.tabs.currentWidget().widget()
        assert dialog.local_models_action_label.isHidden()
        assert dialog.local_model_download_progress_bar.isHidden()
        assert dialog.local_model_download_queue_label.isHidden()
        rows = listing.count()
        assert listing.maximumHeight() == dialog._minimum_list_height_for_rows(
            listing, rows
        )
        assert listing.minimumHeight() < listing.maximumHeight(), "a fixed list"
        assert box.maximumHeight() < 16_000_000, "the group has no cap"

        content.setMinimumHeight(content.height() + 2000)
        _settle(app)
        assert listing.height() == listing.maximumHeight(), "the list kept rows back"
        full = box.height()
        assert full == box.maximumHeight()
        content.setMinimumHeight(content.height() + 400)
        _settle(app)

        assert box.height() == full, "the group grew to fill the page"
    finally:
        dialog.close()
        settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
        app.processEvents()


def test_local_models_list_follows_the_row_count(monkeypatch):
    """The list's bounds follow the roster, few models and many: at least three
    rows (fewer if the roster is shorter) up to all of them."""
    monkeypatch.setattr(
        "stt_app.settings_dialog_local.VALID_MODEL_SIZES", ["tiny", "base", "large-v3"]
    )
    app, dialog = _models_tab_dialog(monkeypatch)
    try:
        listing = dialog.local_models_list
        rows = dialog._minimum_list_height_for_rows
        assert listing.count() == 3
        assert listing.minimumHeight() == rows(listing, 3)
        assert listing.maximumHeight() == rows(listing, 3)

        names = [f"model-{index}" for index in range(40)]
        monkeypatch.setattr("stt_app.settings_dialog_local.VALID_MODEL_SIZES", names)
        dialog._apply_local_model_scan_result([])
        _settle(app)

        assert listing.count() == 40
        assert listing.minimumHeight() == rows(listing, 3)
        assert listing.maximumHeight() == rows(listing, 40)
    finally:
        dialog.close()
        settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
        app.processEvents()


def test_a_list_minimum_below_qt_s_own_floor_is_still_its_preferred_height():
    """A layout prefers `max(sizeHint, minimumSizeHint)`, and a list's own
    `minimumSizeHint` is 76 px here: with a three-row minimum of 66 px the
    group's height cap counted 10 px the list never took, a label above the
    buttons got them, and the buttons moved when a download started."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from stt_app.settings_dialog_helpers import MinimumHeightHintListWidget

    container = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(container)
    listing = MinimumHeightHintListWidget()
    listing.setMinimumHeight(20)
    listing.setMaximumHeight(300)
    layout.addWidget(listing)
    # A hidden widget is an empty layout item with no size at all.
    container.show()
    try:
        item = layout.itemAt(0)
        assert (
            listing.minimumHeight() < QtWidgets.QListWidget().minimumSizeHint().height()
        )

        assert item.sizeHint().height() == 20
        assert item.minimumSize().height() == 20
    finally:
        container.close()
        app.processEvents()


def _start_a_download(dialog, app) -> None:
    """The download area as it looks mid-download with a four-line error path."""
    dialog.local_model_download_progress_bar.setVisible(True)
    dialog._set_download_queue_line(["a model", "another model"])
    dialog.local_model_download_queue_label.setVisible(True)
    dialog.local_models_action_label.setText(
        "Could not write C:\\" + "\\".join(["averyveryverylongfoldername"] * 6)
    )
    _settle(app)


def _end_the_download(dialog, app) -> None:
    dialog.local_model_download_progress_bar.setVisible(False)
    dialog._set_download_queue_line([])
    dialog.local_models_action_label.setText("")
    _settle(app)


@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_a_download_gives_the_list_the_height_it_needs_not_the_page_a_scroll_bar(
    monkeypatch, point_size
):
    """A download's status line, progress bar and queue line (and a long error
    path) used to push the page past its viewport: a scroll bar appeared, the
    page narrowed by its width and everything reflowed sideways. The page is
    sized to fit the idle group with every row and nothing to spare, which a
    fixed-height list could not survive; the list gives rows up instead.

    The real roster, at the three text sizes: with eight models a four-row
    floor left four rows to give up, too few for the download area, and the
    page scrolled at every size (measured 2026-12-08); a three-row floor
    fits."""
    from test_settings_dialog_general_ux import _AppFont

    from stt_app.settings_dialog_local import _LOCAL_LIST_MIN_ROWS

    with _AppFont(point_size):
        _download_keeps_the_page_unscrolled(monkeypatch, _LOCAL_LIST_MIN_ROWS)


def _download_keeps_the_page_unscrolled(monkeypatch, floor_rows):
    app, dialog = _models_tab_dialog(monkeypatch)
    try:
        page = dialog.tabs.currentWidget()
        listing = dialog.local_models_list
        rows = dialog._minimum_list_height_for_rows
        # The idle page with every row: the layout's preferred height with the
        # list at all its rows instead of whatever it prefers.
        content = page.widget()
        width_now = content.width()
        preferred = (
            content.heightForWidth(width_now)
            if content.hasHeightForWidth()
            else content.sizeHint().height()
        )
        idle_full = preferred - listing.sizeHint().height() + listing.maximumHeight()
        chrome = dialog.height() - page.viewport().height()
        dialog.resize(dialog.width(), chrome + idle_full + 4)
        _settle(app)
        if dialog.height() < chrome + idle_full:
            pytest.skip("this screen cannot give the dialog that height")
        assert not page.verticalScrollBar().isVisible()
        width = page.viewport().width()
        assert listing.height() == listing.maximumHeight(), "no row to give up"

        _start_a_download(dialog, app)

        assert not page.verticalScrollBar().isVisible()
        assert page.viewport().width() == width
        assert rows(listing, floor_rows) <= listing.height() < listing.maximumHeight()
    finally:
        dialog.close()
        settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
        app.processEvents()


@pytest.mark.parametrize("roster", [15, 40])
@pytest.mark.parametrize("spare", [False, True])
def test_nothing_clickable_moves_when_the_download_area_comes_and_goes(
    monkeypatch, roster, spare
):
    """The button row sits above the list, so the area that appears below it
    only moves the list's lower edge: Refresh/Download/Cancel/Delete and the
    group above (Local runtime) stay put in idle, download and error states,
    and again when the area collapses under a resting pointer. Tight: the page
    has no spare height and the list yields; spare: the page has room."""
    names = [f"model-{index}" for index in range(roster)]
    monkeypatch.setattr("stt_app.settings_dialog_local.VALID_MODEL_SIZES", names)
    app, dialog = _models_tab_dialog(monkeypatch)
    try:
        page = dialog.tabs.currentWidget()
        listing = dialog.local_models_list
        content = page.widget()
        if spare:
            content.setMinimumHeight(content.height() + 400)
        else:
            # No spare height: as tall as the idle group with every row.
            content.setMinimumHeight(0)
            need = listing.maximumHeight() - listing.height()
            dialog.resize(dialog.width(), dialog.height() - max(need, 0) - 120)
        _settle(app)
        watched = [
            dialog.local_runtime_box,
            dialog.refresh_local_models_button,
            dialog.download_selected_models_button,
            dialog.cancel_model_downloads_button,
            dialog.delete_selected_model_button,
            listing,
        ]

        def tops() -> list[int]:
            _settle(app)
            return [w.mapTo(dialog, QtCore.QPoint(0, 0)).y() for w in watched]

        if listing.height() <= listing.minimumHeight() + 60:
            pytest.skip("the list has no height to give up in this setup")
        idle = tops()
        _start_a_download(dialog, app)
        assert tops() == idle, "starting a download moved something clickable"
        dialog.local_models_action_label.setText("Downloading 'large-v3': approx. 40%")
        assert tops() == idle, "a shorter status line moved something"
        _end_the_download(dialog, app)
        assert tops() == idle, "the area collapsing moved something"
    finally:
        dialog.close()
        settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
        app.processEvents()


def test_arrow_keys_keep_the_current_model_row_in_view_on_a_short_page(monkeypatch):
    """On a short page the list is cut off by the page, not only by itself:
    moving the selection with the arrow keys must scroll the page too."""
    app, dialog = _models_tab_dialog(monkeypatch)
    try:
        dialog.resize(dialog.width(), 400)
        _settle(app)
        page = dialog.tabs.currentWidget()
        listing = dialog.local_models_list
        if not page.verticalScrollBar().isVisible():
            pytest.skip("this screen shows the whole page, nothing to scroll")
        listing.setFocus()
        listing.setCurrentRow(0)
        for _ in range(listing.count() - 1):
            QtTest.QTest.keyClick(listing, QtCore.Qt.Key_Down)
            _settle(app)
            row = listing.visualItemRect(listing.currentItem())
            top = listing.viewport().mapTo(page.viewport(), row.topLeft())
            assert page.viewport().rect().contains(top), listing.currentRow()
    finally:
        dialog.close()
        settings_dialog_module._LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
        app.processEvents()


# ------------------------------------------------------------------
# Save behaviour: dialog stays open, emits settings_changed signal
# ------------------------------------------------------------------


def test_save_emits_settings_changed_signal_for_real_changes():
    """_save() emits settings_changed for changes and does NOT close the dialog."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    received: list[bool] = []
    dialog.settings_changed.connect(lambda: received.append(True))

    dialog.vad_checkbox.setChecked(True)
    dialog._save()

    assert store.saved is not None
    assert store.saved.vad_enabled is True
    assert len(received) == 1, "settings_changed signal should fire once"
    # Dialog must still be visible (not closed via accept)
    assert dialog.result() != QtWidgets.QDialog.Accepted
    _ = app


def test_save_without_changes_does_not_emit_settings_changed():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    received: list[bool] = []
    dialog.settings_changed.connect(lambda: received.append(True))

    dialog._save()

    assert store.saved is None
    assert received == []
    assert "no settings changes" in dialog._save_status_label.text().lower()
    _ = app


def test_save_shows_status_feedback_for_real_changes():
    """_save() shows a status message in the save-status label."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog._save_status_label.text() == ""
    dialog.vad_checkbox.setChecked(True)
    dialog._save()
    assert "saved" in dialog._save_status_label.text().lower()
    _ = app


def test_save_persists_optional_show_overlay_hotkey():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    # The overlay hotkey ships preset for the out-of-the-box experience.
    assert dialog.show_overlay_hotkey_edit.keySequence().toString() == "Ctrl+Alt+F11"

    # Clearing the field disables the hotkey: it must save as empty, not
    # fall back to any default combo.
    dialog.show_overlay_hotkey_edit.clear()
    dialog._save()
    assert store.saved is not None
    assert store.saved.show_overlay_hotkey == ""

    dialog.show_overlay_hotkey_edit.setKeySequence(QtGui.QKeySequence("Ctrl+Alt+F10"))
    dialog._save()
    assert store.saved.show_overlay_hotkey == "Ctrl+Alt+F10"
    _ = app


def test_save_persists_repaste_hotkey_and_new_toggles():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.repaste_hotkey_edit.keySequence().isEmpty()
    dialog.repaste_hotkey_edit.setKeySequence(QtGui.QKeySequence("Ctrl+Alt+F9"))
    dialog.completion_beep_checkbox.setChecked(True)
    dialog._select_combo_data(dialog.completion_beep_tone_combo, "high")
    dialog.tray_middle_click_checkbox.setChecked(False)
    dialog._save()

    assert store.saved is not None
    assert store.saved.repaste_hotkey == "Ctrl+Alt+F9"
    assert store.saved.completion_beep_enabled is True
    assert store.saved.completion_beep_tone == "high"
    assert store.saved.tray_middle_click_toggle is False

    dialog.repaste_hotkey_edit.clear()
    dialog._save()
    assert store.saved.repaste_hotkey == ""
    _ = app


def test_save_rejects_repaste_hotkey_conflicts(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    errors: list[str] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "critical",
        lambda _parent, title, _text: errors.append(title),
    )

    # Conflicts with the preset overlay hotkey (Ctrl+Alt+F11).
    dialog.repaste_hotkey_edit.setKeySequence(QtGui.QKeySequence("Ctrl+Alt+F11"))
    dialog._save()
    assert errors == ["Hotkey conflict"]
    assert store.saved is None
    _ = app


def test_save_rejects_show_overlay_hotkey_conflicts(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    errors: list[str] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "critical",
        lambda _parent, title, _text: errors.append(title),
    )

    # Conflicts with the main recording hotkey (default Ctrl+Alt+Space).
    dialog.show_overlay_hotkey_edit.setKeySequence(QtGui.QKeySequence("Ctrl+Alt+Space"))
    dialog._save()
    assert errors == ["Hotkey conflict"]
    assert store.saved is None

    # Conflicts with the cancel hotkey (default Ctrl+Alt+F12).
    dialog.show_overlay_hotkey_edit.setKeySequence(QtGui.QKeySequence("Ctrl+Alt+F12"))
    dialog._save()
    assert errors == ["Hotkey conflict", "Hotkey conflict"]
    assert store.saved is None
    _ = app


def test_check_for_updates_button_reports_up_to_date(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(settings_dialog_module.threading, "Thread", _ImmediateThread)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        update_check_runner=lambda: UpdateCheckResult(
            current_version="0.4.1",
            latest_version="0.4.1",
            latest_tag="v0.4.1",
        ),
    )

    dialog.check_updates_button.click()

    assert dialog.check_updates_button.isEnabled() is True
    assert dialog._save_status_label.text() == "Already up to date"
    _ = app


def test_settings_dialog_has_tab_stylesheet():
    """Tab widget should have distinct styling for selected/hover tabs."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    stylesheet = dialog.tabs.styleSheet()
    assert "QTabBar::tab:selected" in stylesheet
    assert "QTabBar::tab:hover" in stylesheet
    assert "border-bottom: 2px solid #bbb" in stylesheet
    assert "font-weight: bold" not in stylesheet
    _ = app


def test_settings_tabs_use_scroll_areas_and_scroll_buttons():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    for index in range(dialog.tabs.count()):
        widget = dialog.tabs.widget(index)
        assert isinstance(widget, QtWidgets.QScrollArea)
        assert widget.widgetResizable() is True
        assert widget.sizeAdjustPolicy() == QtWidgets.QAbstractScrollArea.AdjustIgnored
        # The Benchmark tab never scrolls sideways (the minimum width covers
        # it); the others do when their content is wider than the dialog.
        assert widget.horizontalScrollBarPolicy() == (
            QtCore.Qt.ScrollBarAlwaysOff
            if index == dialog._benchmark_tab_index
            else QtCore.Qt.ScrollBarAsNeeded
        )

    assert dialog.tabs.tabBar().usesScrollButtons() is True
    assert dialog.tabs.tabBar().elideMode() == QtCore.Qt.ElideRight
    _ = app


def test_history_and_import_are_separate_tabs():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    tab_labels = [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())]
    assert "History" in tab_labels
    assert "Import Audio" in tab_labels
    assert dialog._history_tab is not dialog._import_tab
    _ = app


def test_settings_dialog_window_has_native_minimize_button():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    flags = dialog.windowFlags()
    assert bool(flags & QtCore.Qt.Window)
    assert bool(flags & QtCore.Qt.WindowSystemMenuHint)
    assert bool(flags & QtCore.Qt.WindowMinimizeButtonHint)
    assert bool(flags & QtCore.Qt.WindowMaximizeButtonHint)
    assert bool(flags & QtCore.Qt.WindowCloseButtonHint)
    _ = app


def test_settings_dialog_can_enter_maximized_state():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    dialog.showMaximized()
    app.processEvents()

    assert dialog.isMaximized() is True
    _ = app


def test_settings_dialog_applies_custom_scrollbar_stylesheet():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    stylesheet = dialog.styleSheet()
    assert "QScrollBar:vertical" in stylesheet
    assert "width: 12px" in stylesheet
    assert "QScrollBar:horizontal" in stylesheet
    _ = app


def test_general_tab_explains_paste_mode_and_clipboard_retention_separately():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert "WM_PASTE" in dialog.paste_mode_combo.toolTip()
    assert "SendInput simulates the real Ctrl+V" in dialog.paste_mode_combo.toolTip()
    assert "some modern apps ignore" in dialog.paste_mode_combo.toolTip()
    assert "Auto works for almost every app" in dialog.paste_mode_hint_label.text()
    assert "only if nothing is pasted" in dialog.paste_mode_hint_label.text()
    assert "previous clipboard contents are restored" in (
        dialog.keep_clipboard_checkbox.toolTip()
    )
    _ = app


def test_general_tab_local_engine_names_the_one_local_model_that_streams():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(engine="local")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.engine_combo.currentText() == "Local (on this PC) (default)"
    note = dialog.remote_model_note_label.text()
    assert f"only {LOCAL_STREAMING_MODEL_NAME} streams" in note
    _ = app


def test_history_size_allows_unlimited_zero_and_persists():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    dialog.history_max_spin.setValue(0)
    dialog._save()

    assert store.saved is not None
    assert store.saved.history_max_items == 0
    _ = app


def test_history_import_engine_selection_applies_without_switching_main_engine():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _Controller:
        def __init__(self):
            self.received_engine = None
            self.received_model = None

        def transcribe_audio_file(self, _path: str, settings_override=None):
            self.received_engine = getattr(settings_override, "engine", None)
            self.received_model = getattr(settings_override, "openai_model", None)
            return True, "ok"

    controller = _Controller()
    store = _FakeSettingsStore(AppSettings(engine="local", model_size="large-v3"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=controller,
    )

    openai_idx = dialog.import_engine_combo.findData("openai")
    dialog.import_engine_combo.setCurrentIndex(openai_idx)
    model_idx = dialog.import_model_combo.findData("gpt-transcribe")
    dialog.import_model_combo.setCurrentIndex(model_idx)
    settings = dialog._build_current_settings(
        engine_override="openai",
        model_override="gpt-transcribe",
    )
    dialog._transcribe_import_file("dummy.wav", settings)

    assert controller.received_engine == "openai"
    assert controller.received_model == "gpt-transcribe"
    assert dialog.engine_combo.currentData() == "local"
    assert dialog.model_combo.currentData() == "large-v3"
    _ = app


def test_import_start_transcribes_without_confirmation(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(settings_dialog_module.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: pytest.fail("Import should start without confirmation"),
    )

    class _Controller:
        def transcribe_audio_file(
            self,
            _path: str,
            settings_override=None,
            progress_callback=None,
        ):
            return True, "imported text"

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(engine="local")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=_Controller(),
    )
    import_path = tmp_path / "dummy.wav"
    import_path.write_bytes(b"RIFF")
    dialog._set_selected_import_file(str(import_path))

    dialog._transcribe_selected_import_file()

    assert dialog.import_result_label.text() == "Transcription finished."
    assert dialog.import_result_text.toPlainText() == "imported text"
    _ = app


@pytest.mark.parametrize(
    ("saved", "draft", "before_save", "after_save"),
    [
        ("", "Splonk => Splunk", "Open Splonk.", "Open Splunk."),
        ("Splonk => Splunk", "", "Open Splunk.", "Open Splonk."),
    ],
)
def test_import_only_applies_saved_personal_corrections(
    monkeypatch, tmp_path, saved, draft, before_save, after_save
):
    store = _FakeSettingsStore(AppSettings(engine="local", personal_corrections=saved))
    history = TranscriptHistoryStore(tmp_path / "history.json")
    controller, app = make_controller(settings_store=store, history_store=history)
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=controller,
    )
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda *_args, **_kwargs: SimpleNamespace(
            transcribe_batch=lambda _audio: "Open Splonk."
        ),
    )
    monkeypatch.setattr(
        settings_dialog_import_module,
        "threading",
        SimpleNamespace(Thread=_ImmediateThread),
    )
    monkeypatch.setattr(
        "stt_app.personal_corrections_dialog.PersonalCorrectionsDialog.edit",
        lambda *_args: draft,
    )
    try:
        dialog.personal_corrections_button.click()
        assert dialog.has_unsaved_changes()
        assert store.load().personal_corrections == saved

        audio = tmp_path / "speech.wav"
        audio.write_bytes(b"RIFF")
        dialog.tabs.setCurrentWidget(dialog._import_tab)
        dialog._set_selected_import_file(str(audio))
        dialog.import_start_button.click()
        app.processEvents()
        assert dialog.import_result_text.toPlainText() == before_save
        assert [entry.text for entry in history.load()] == [before_save]

        dialog._save_button.click()
        assert store.load().personal_corrections == draft
        dialog.import_start_button.click()
        app.processEvents()
        assert dialog.import_result_text.toPlainText() == after_save
        assert [entry.text for entry in history.load()] == [before_save, after_save]
    finally:
        dialog.close()
        controller.shutdown()


def test_import_blocks_typed_unsaved_remote_key_instead_of_using_stored_key(
    monkeypatch,
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(settings_dialog_module.threading, "Thread", _ImmediateThread)

    class _Controller:
        calls = 0

        def transcribe_audio_file(self, *_args, **_kwargs):
            self.calls += 1
            return True, "must not run"

    secrets = _FakeSecretStore()
    secrets.set_api_key("openai", "stored-old-key")
    controller = _Controller()
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(engine="local")),
        secret_store=secrets,
        app_logger=_FakeLogger(),
        controller=controller,
    )
    openai_idx = dialog.import_engine_combo.findData("openai")
    dialog.import_engine_combo.setCurrentIndex(openai_idx)
    dialog.openai_key_edit.setText("typed-new-key")
    import_path = tmp_path / "dummy.wav"
    import_path.write_bytes(b"RIFF")
    dialog._set_selected_import_file(str(import_path))

    dialog._transcribe_selected_import_file()

    assert controller.calls == 0
    assert "typed but not saved" in dialog.import_result_text.toPlainText()
    assert "Save API keys" in dialog.import_result_text.toPlainText()
    _ = app


def test_standalone_import_keeps_success_when_transcriber_close_fails(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class _Transcriber:
        def transcribe_batch(self, _path):
            return "successful transcript"

        def close(self):
            raise RuntimeError("close failed")

    monkeypatch.setattr(
        "stt_app.transcriber.create_transcriber",
        lambda *_args, **_kwargs: _Transcriber(),
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    result = dialog._transcribe_import_file("dummy.wav", AppSettings())

    assert result == (True, "successful transcript")
    _ = app


def test_import_start_rejects_missing_selected_file():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(engine="local")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._set_selected_import_file("missing.wav")

    dialog._transcribe_selected_import_file()

    assert "no longer exists" in dialog.import_result_label.text()
    assert dialog.import_start_button.isEnabled() is False
    _ = app


def test_import_progress_callback_is_passed_to_controller(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(settings_dialog_module.threading, "Thread", _ImmediateThread)
    received_progress_callback = []

    class _Controller:
        def transcribe_audio_file(
            self,
            _path: str,
            settings_override=None,
            progress_callback=None,
        ):
            received_progress_callback.append(callable(progress_callback))
            if progress_callback is not None:
                progress_callback("Uploading audio to provider...")
            return True, "ok"

    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(engine="local")),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=_Controller(),
    )
    dialog._set_selected_import_file("dummy.wav")

    dialog._start_import_transcription("dummy.wav")

    assert received_progress_callback == [True]
    assert dialog.import_result_text.toPlainText() == "ok"
    _ = app


def test_import_result_has_copy_button_and_resizable_result_area(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    clipboard = _FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    assert dialog.import_splitter.orientation() == QtCore.Qt.Vertical
    assert dialog.import_splitter.childrenCollapsible() is False
    assert dialog.import_result_text.sizePolicy().verticalPolicy() == (
        QtWidgets.QSizePolicy.Expanding
    )
    assert dialog.import_copy_button.isEnabled() is False
    assert dialog.import_copy_button.minimumWidth() >= (
        dialog.import_copy_button.sizeHint().width()
    )

    dialog._finish_import_transcription(True, "imported text")
    dialog.import_copy_button.click()

    assert dialog.import_copy_button.isEnabled() is True
    assert clipboard.text() == "imported text"
    assert dialog.import_copy_button.text() == "Copied"
    _ = app


def test_import_failure_details_are_copyable():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    detail = "AssemblyAI transcription failed: speech_model is deprecated."

    dialog._finish_import_transcription(False, detail)

    assert detail in dialog.import_result_label.text()
    assert detail in dialog.import_result_text.toPlainText()
    assert dialog.import_copy_button.isEnabled() is True
    assert dialog.import_result_label.textInteractionFlags() & (
        QtCore.Qt.TextSelectableByMouse | QtCore.Qt.TextSelectableByKeyboard
    )
    _ = app


def test_an_import_history_refused_shows_its_transcript_and_no_settings_advice():
    """The last recording's import whose entry history refused ended with
    "Fix the settings and try again." -- no settings were wrong -- and the
    transcript sat inside that advice in the copied result."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._last_recording_store = SimpleNamespace(
        is_managed_audio_path=lambda _path: True
    )
    reason = "The transcript could not be saved to history (see the log)."

    dialog._finish_import_transcription(
        False, unsaved_transcript_failure(reason, "the imported words")
    )

    assert dialog.import_result_label.text() == (
        f"Failed: {reason} The last recording remains available."
    )
    assert dialog.import_result_text.toPlainText() == "the imported words"
    assert dialog.import_copy_button.isEnabled() is True
    _ = app


@pytest.mark.parametrize(
    "selection",
    ("use_last", "settings_history", "standalone", "picker", "picker_alias"),
)
def test_import_does_not_send_a_replacement_for_the_selected_recording(
    monkeypatch, tmp_path, selection
):
    recording_store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    first = recording_store.save_recording(
        b"RIFF-first", keep_after_success=True, language_mode="fr"
    )
    assert recording_store.mark_completed(expected_recording_id=first.recording_id)
    entry = dataclasses.replace(
        _history_entry("first"), source_recording_id=first.recording_id
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    history.save([entry])
    controller, app = make_controller(
        history_store=history, last_recording_store=recording_store
    )
    provider_calls = []

    def transcribe(audio_source, *_args):
        provider_calls.append(audio_source)
        return "transcribed"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    monkeypatch.setattr(
        "stt_app.transcriber.create_transcriber",
        lambda *_args, **_kwargs: SimpleNamespace(transcribe_batch=transcribe),
    )
    monkeypatch.setattr(
        settings_dialog_import_module,
        "threading",
        SimpleNamespace(Thread=_ImmediateThread),
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(
            AppSettings(engine="local", model_size="large-v3")
        ),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=None if selection == "standalone" else controller,
        last_recording_store=recording_store,
    )
    dialog._history_store = history
    try:
        selected_path = recording_store.audio_path
        if selection == "settings_history":
            dialog._refresh_history_list(force=True)
            dialog.history_list.item(0).setSelected(True)
            dialog._prepare_selected_history_retranscription()
        elif selection in {"picker", "picker_alias"}:
            if selection == "picker_alias":
                siblings = tmp_path / "other"
                siblings.mkdir()
                selected_path = siblings / ".." / recording_store.audio_path.name
            dialog.tabs.setCurrentWidget(dialog._import_tab)
            dialog.import_file_button.click()
            chooser = dialog._import_file_dialog
            assert chooser is not None
            chooser.fileSelected.emit(str(selected_path))
        else:
            assert dialog._select_last_recording_file()
        assert dialog._selected_import_file_path == str(selected_path)
        assert dialog.import_start_button.isEnabled()

        assert controller._persist_last_recording_audio(b"RIFF-second", "en")
        dialog._transcribe_selected_import_file()
        app.processEvents()

        assert provider_calls == []
        assert (
            "selected recording was replaced or removed"
            in dialog.import_result_label.text()
        )
        assert not dialog.import_start_button.isEnabled()
        assert (
            controller._last_persisted_recording_id
            == recording_store.load().recording_id
        )
        assert recording_store.load().status == "captured"
        assert len(history.load()) == 1
    finally:
        dialog.close()
        controller.shutdown()


def test_select_last_recording_sets_selected_file(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setenv("APPDATA", str(tmp_path))

    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    path = debug_audio_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF")

    dialog._select_last_recording_file()

    assert str(path) in dialog.import_selected_file_label.text()
    assert dialog.import_start_button.isEnabled() is True
    _ = app


def test_select_last_recording_prefers_newest_archived_recording(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    archive_dir = tmp_path / "recordings"
    archive_dir.mkdir()

    store = _FakeSettingsStore(
        AppSettings(
            save_all_recordings=True,
            recordings_dir=str(archive_dir),
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )

    managed_store = LastRecordingStore()
    managed_store.save_recording(b"RIFF-old", keep_after_success=True)
    managed_store.mark_completed()
    managed = debug_audio_path()
    archived = archive_dir / "recording_20260428_101500_000000.wav"
    archived.write_bytes(b"RIFF-new")
    os.utime(managed, (100, 100))
    os.utime(archived, (200, 200))

    dialog._select_last_recording_file()

    assert str(archived) in dialog.import_selected_file_label.text()
    _ = app


def test_settings_history_double_click_copies_entry(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_history_entry("alpha"), _history_entry("beta")])

    copied: list[str] = []

    class _FakeClipboard:
        def setText(self, text: str) -> None:
            copied.append(text)

    monkeypatch.setattr(clipboard_copy, "_writer", _FakeClipboard().setText)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(history_max_items=20)),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history_store
    dialog._refresh_history_list(force=True)

    item = dialog.history_list.item(0)
    dialog.history_list.itemDoubleClicked.emit(item)

    entry = item.data(QtCore.Qt.UserRole)
    assert copied == [entry.text]
    assert dialog.history_copy_button.text() == "Copied"
    _ = app


def _local_model_row_text(dialog: SettingsDialog, model_name: str) -> str:
    for index in range(dialog.local_models_list.count()):
        item = dialog.local_models_list.item(index)
        if str(item.data(QtCore.Qt.UserRole) or "") == model_name:
            return item.text()
    raise AssertionError(f"{model_name} is not listed")


def test_waiting_downloads_show_their_place_in_the_queue():
    """Several rows reading only "Queued" hid which model starts next.

    One download runs at a time, so the order of the waiting ones is the only
    thing that answers "when does mine start".
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    with dialog._local_model_download_lock:
        dialog._local_model_download_active = ("large-v3-turbo", "")
        dialog._local_model_download_worker_running = True
        dialog._local_model_download_queue.extend(
            [("parakeet-tdt-0.6b-v3", ""), ("fluid-speech-pro", ""), ("large-v3", "")]
        )

    dialog._refresh_local_models_list([])

    assert "Downloading" in _local_model_row_text(dialog, "large-v3-turbo")
    assert "Queued, 1 of 3" in _local_model_row_text(dialog, "parakeet-tdt-0.6b-v3")
    assert "Queued, 2 of 3" in _local_model_row_text(dialog, "fluid-speech-pro")
    assert "Queued, 3 of 3" in _local_model_row_text(dialog, "large-v3")

    dialog.deleteLater()
    _ = app


def test_a_single_waiting_download_shows_no_place_number():
    """ "Queued, 1 of 1" is noise; the number only helps when there is an order."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    with dialog._local_model_download_lock:
        dialog._local_model_download_active = ("large-v3-turbo", "")
        dialog._local_model_download_worker_running = True
        dialog._local_model_download_queue.append(("large-v3", ""))

    dialog._refresh_local_models_list([])

    row = _local_model_row_text(dialog, "large-v3")
    assert "Queued" in row
    assert "of 1" not in row

    dialog.deleteLater()
    _ = app


def test_the_delete_prompt_names_every_folder_it_will_remove(monkeypatch, tmp_path):
    """ "Removes downloaded files from disk" did not say which disk.

    The inventory searches the Model Dir *and* the default Hugging Face cache,
    so a model listed once can live in either, and the shared default cache
    also holds models other tools put there. A user deleting what they believe
    is their Model Dir copy could take the shared one with it, with nothing on
    screen to say so.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    model_dir = tmp_path / "models"
    in_model_dir = model_dir / "models--Systran--faster-whisper-large-v3"
    in_model_dir.mkdir(parents=True)
    shared = tmp_path / "shared-cache"
    in_shared = shared / "models--Systran--faster-whisper-large-v3"
    in_shared.mkdir(parents=True)

    shown: list[str] = []

    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3"],
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.delete_cached_model",
        lambda _model_name, _model_dir="": 1,
    )
    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.default_hf_cache_dir",
        lambda: str(shared),
    )

    def _capture(parent, title, text, *args, **kwargs):
        shown.append(text)
        return QtWidgets.QMessageBox.No

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", _capture)

    store = _FakeSettingsStore(AppSettings())
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog.model_dir_edit.setText(str(model_dir))
    dialog.tabs.setCurrentIndex(dialog._local_tab_index)
    _wait_for_local_models(dialog, "large-v3", cached=True)
    _select_local_model_names(dialog, "large-v3")

    dialog._delete_selected_cached_model()

    assert shown, "no confirmation was shown"
    prompt = shown[0]
    assert str(in_model_dir) in prompt, (
        f"the Model Dir copy is not named in the prompt: {prompt}"
    )
    assert str(in_shared) in prompt, (
        "the shared default-cache copy is deleted too but is not named in the "
        f"prompt: {prompt}"
    )
    _ = app


@pytest.mark.parametrize("download_still_running", [True, False])
def test_delete_preserves_folders_when_the_cache_changes_during_confirmation(
    monkeypatch, tmp_path, download_still_running
):
    from stt_app.model_download_coordinator import model_download_coordinator
    from stt_app.transcriber import local_faster_whisper

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    model_dir = tmp_path / "models"
    model_folder = "models--Systran--faster-whisper-large-v3"
    declared = model_dir / model_folder
    declared.mkdir(parents=True)
    newly_discovered = tmp_path / "default" / model_folder
    monkeypatch.setattr(
        local_faster_whisper,
        "default_hf_cache_dir",
        lambda: str(newly_discovered.parent),
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda _model_dir="": ["large-v3"],
    )
    monkeypatch.setattr("stt_app.settings_dialog.threading.Thread", _ImmediateThread)
    coordinator = model_download_coordinator()

    def confirm(parent, title, prompt, *args, **kwargs):
        assert str(declared) in prompt
        assert str(newly_discovered) not in prompt
        if download_still_running:
            coordinator.acquire("large-v3", str(model_dir), explicit=False)
        else:
            newly_discovered.mkdir(parents=True)
        return QtWidgets.QMessageBox.Yes

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", confirm)
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings(model_dir=str(model_dir))),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    try:
        dialog.tabs.setCurrentIndex(dialog._local_tab_index)
        _wait_for_local_models(dialog, "large-v3", cached=True)
        _select_local_model_names(dialog, "large-v3")

        dialog._delete_selected_cached_model()

        assert declared.is_dir()
        feedback = dialog.local_models_action_label.text().lower()
        if download_still_running:
            assert "download" in feedback and "try again" in feedback
        else:
            assert newly_discovered.is_dir()
            assert "folders changed" in feedback and "try again" in feedback
    finally:
        if download_still_running:
            coordinator.release("large-v3", str(model_dir), succeeded=False)
        dialog.deleteLater()
    _ = app


def test_an_overlay_only_difference_is_not_a_settings_change():
    """Pressing Save after moving the overlay slider must do nothing.

    The overlay writes `overlay_opacity_percent` and `overlay_always_on_top`
    straight to the store, and the save reads exactly those back from it -- so
    comparing them against `_loaded_settings`, the dialog-open snapshot,
    reported a change the dialog had not made. The file was rewritten with the
    bytes already in it, the status said "Settings saved", and
    `settings_changed` had the controller unregister and re-register all four
    global hotkeys.
    """
    dialog, store, app = _dialog_with_store(
        AppSettings(overlay_opacity_percent=90, overlay_always_on_top=True)
    )
    emitted: list[int] = []
    dialog.settings_changed.connect(lambda: emitted.append(1))
    store._settings = dataclasses.replace(
        store._settings, overlay_opacity_percent=55, overlay_always_on_top=False
    )

    dialog._save()

    assert store.saved is None
    assert emitted == []
    assert dialog._save_status_label.text() == "No settings changes"
    # And the overlay's own values are still the ones on disk.
    assert store.load().overlay_opacity_percent == 55
    assert store.load().overlay_always_on_top is False
    dialog.deleteLater()
    _ = app


def test_a_real_change_still_saves_next_to_an_overlay_one():
    """The gate must not swallow an edit that arrives with an overlay change."""
    dialog, store, app = _dialog_with_store(
        AppSettings(overlay_opacity_percent=90, keep_transcript_in_clipboard=False)
    )
    emitted: list[int] = []
    dialog.settings_changed.connect(lambda: emitted.append(1))
    store._settings = dataclasses.replace(store._settings, overlay_opacity_percent=55)
    dialog.keep_clipboard_checkbox.setChecked(True)

    dialog._save()

    assert store.saved is not None
    assert store.saved.keep_transcript_in_clipboard is True
    # The overlay's value is carried through, not reverted to the snapshot.
    assert store.saved.overlay_opacity_percent == 55
    assert emitted == [1]
    dialog.deleteLater()
    _ = app


def test_replacing_a_key_saves_the_key_and_not_the_settings():
    """The one change the settings snapshot cannot see.

    A new value for a provider that already had one leaves every `has_*_key`
    flag as it was, so `AppSettings` is byte-identical -- which is exactly why
    `provider_keys_changed` exists. The settings file must not be rewritten for
    it, and the status must say what actually happened.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(has_openai_key=True))
    secret_store = _FakeSecretStore()
    secret_store.set_api_key("openai", "sk-old")
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=secret_store,
        app_logger=_FakeLogger(),
    )
    providers: list[list[str]] = []
    dialog.provider_keys_changed.connect(providers.append)

    dialog.openai_key_edit.setText("sk-new")
    dialog._save()

    assert secret_store.get_api_key("openai") == "sk-new"
    assert providers == [["openai"]]
    assert store.saved is None, "a key replacement rewrote settings.json"
    assert "API keys saved" in dialog._save_status_label.text()
    dialog.deleteLater()
    _ = app


class _CountingHistoryStore:
    """Just enough of the history store for the save path's trim decision."""

    def __init__(self, count: int) -> None:
        self._count = count
        self.trimmed_to: list[int] = []

    def count(self) -> int:
        return self._count

    def load_for_edit(self) -> list[None]:
        return [None] * self._count

    def apply_max_items(self, limit: int) -> None:
        self.trimmed_to.append(int(limit))
        if limit > 0:
            self._count = min(self._count, int(limit))


def test_an_untouched_save_keeps_a_limit_the_history_dialog_raised():
    """`history_max_items` is written from outside this dialog too.

    `history_dialog._persist_limit` writes it straight to the store and tells
    only the controller, so the Settings snapshot and its spin box still show
    the old number. Writing the whole snapshot-derived object back therefore
    reverted the limit -- and the trim that follows a limit change then deletes
    the transcripts above it. Measured before this: limit raised to 800, 700
    entries held, Save pressed with nothing touched, and the next dictation
    would have destroyed 201 of them.
    """
    dialog, store, app = _dialog_with_store(AppSettings(history_max_items=500))
    history = _CountingHistoryStore(700)
    dialog._history_store = history
    assert dialog.history_max_spin.value() == 500
    # The standalone History dialog raises the limit while Settings is open.
    store._settings = dataclasses.replace(store._settings, history_max_items=800)

    dialog._save()

    # `store.saved is None` is what carries this: the fake's `load()` returns
    # whatever was last set on it, so it cannot contradict a bad write.
    assert store.saved is None
    assert store.load().history_max_items == 800
    assert history.trimmed_to == []
    assert dialog._save_status_label.text() == "No settings changes"
    dialog.deleteLater()
    _ = app


def test_a_key_save_keeps_a_limit_the_history_dialog_raised():
    """The key-only path built its object from the same stale snapshot."""
    dialog, store, app = _dialog_with_store(AppSettings(history_max_items=500))
    dialog.openai_key_edit.setText("sk-new")
    store._settings = dataclasses.replace(store._settings, history_max_items=800)

    dialog._save_api_keys_only()

    # Assert on what was written. `_FakeSettingsStore.load()` does not reflect
    # a save, so reading it back could not fail whatever the dialog wrote.
    assert dialog._secret_store.get_api_key("openai") == "sk-new"
    assert store.saved is not None, "the key metadata was never persisted"
    assert store.saved.has_openai_key is True
    assert store.saved.history_max_items == 800
    dialog.deleteLater()
    _ = app


def test_the_merge_still_holds_on_the_second_save_of_one_session(monkeypatch):
    """The merge above used to hold for exactly one save, then destroy data.

    `_save` ended by assigning the *merged* object to `_loaded_settings`, the
    same snapshot the edit diff reads -- so it absorbed the external 800 while
    the spin box went on showing 500. The next save therefore read that 500 as
    a genuine edit, wrote it, and trimmed the store to it. Measured on the real
    `SettingsStore`: 700 entries, two saves with nothing touched between them,
    200 transcripts deleted behind a prompt naming a limit the user never
    chose -- and silently, with no prompt at all, whenever the history was
    smaller than the limit.
    """
    dialog, store, app = _dialog_with_store(AppSettings(history_max_items=500))
    history = _CountingHistoryStore(700)
    dialog._history_store = history
    store._settings = dataclasses.replace(store._settings, history_max_items=800)
    asked: list[str] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda _p, _t, text, *a, **k: asked.append(text) or QtWidgets.QMessageBox.Yes,
    )

    # Two unrelated edits, one per save. Neither says anything about history.
    dialog.completion_beep_checkbox.setChecked(True)
    dialog._save()
    dialog.tray_middle_click_checkbox.setChecked(False)
    dialog._save()

    assert store.load().history_max_items == 800, (
        "the second save reverted the limit the History dialog had raised"
    )
    assert history.trimmed_to == [], f"transcripts were trimmed: {history.trimmed_to}"
    assert asked == [], f"a trim was proposed for a limit nobody set: {asked}"
    # The edits themselves must still have landed.
    assert store.load().completion_beep_enabled is True
    assert store.load().tray_middle_click_toggle is False
    dialog.deleteLater()
    _ = app


def test_an_edit_taken_back_in_the_same_session_is_still_written():
    """The other direction, and why the baseline advances on every save.

    The diff baseline has to keep describing the widgets, so a save re-records
    it. Freezing it at the dialog-open snapshot instead fixes the revert above
    and breaks this: set a checkbox, save, change your mind, set it back, and
    the second save finds the box agreeing with the dialog-open value again,
    calls it no edit, and leaves the first save's value on disk.
    """
    dialog, store, app = _dialog_with_store(AppSettings(tray_middle_click_toggle=True))

    dialog.tray_middle_click_checkbox.setChecked(False)
    dialog._save()
    assert store.load().tray_middle_click_toggle is False
    dialog.tray_middle_click_checkbox.setChecked(True)
    dialog._save()

    assert store.load().tray_middle_click_toggle is True, (
        "taking an edit back within one dialog session wrote nothing"
    )
    dialog.deleteLater()
    _ = app


def test_an_overlay_language_pick_survives_every_save_not_only_the_first():
    """`_language_mode_for_save` had the same one-save shape.

    It defers an untouched combo to what is on disk by comparing the combo
    against the snapshot. Read against `_loaded_settings` that held once: the
    snapshot absorbed the deferred "de", the combo did not, and the next save
    saw the two differ and read the untouched combo as a deliberate "auto".
    """
    dialog, store, app = _dialog_with_store(
        AppSettings(engine="deepgram", language_mode="auto")
    )
    assert dialog.language_combo.count() > 1, "the combo offers no explicit language"
    # The overlay's Lang button picks German while the dialog is open.
    store._settings = dataclasses.replace(store._settings, language_mode="de")

    for index in range(3):
        dialog.completion_beep_checkbox.setChecked(index % 2 == 0)
        dialog._save()
        assert store.load().language_mode == "de", (
            f"save {index + 1} reverted the overlay's language pick"
        )

    assert dialog.language_combo.currentData() == "auto", (
        "the test moved the combo, so it no longer covers an untouched one"
    )
    dialog.deleteLater()
    _ = app


def test_a_key_save_does_not_swallow_a_language_pick_not_yet_saved():
    """The key path re-records the baseline too, but must not claim the combo.

    It writes no language, so recording the combo's pending value as "already
    baselined" would make the following settings save treat a combo the user
    had genuinely changed as untouched, and defer to disk instead.
    """
    dialog, store, app = _dialog_with_store(
        AppSettings(engine="deepgram", language_mode="auto")
    )
    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("en"))
    dialog.openai_key_edit.setText("sk-new")

    dialog._save_api_keys_only()
    dialog._save()

    assert store.load().language_mode == "en", (
        "the key save swallowed the language the user had picked"
    )
    dialog.deleteLater()
    _ = app


def test_a_key_metadata_edit_can_be_taken_back_in_the_same_session():
    """The key path re-records the baseline for the same reason `_save` does.

    It writes the insecure-storage flag, the Azure endpoint and the key-present
    flags from widgets, so leaving the baseline behind makes them permanent for
    the session: enable the fallback, save keys, decide against it, save keys
    again, and the second save finds the box agreeing with the dialog-open
    value and writes nothing.
    """
    dialog, store, app = _dialog_with_store(
        AppSettings(allow_insecure_key_storage=False)
    )

    dialog.insecure_key_storage_checkbox.setChecked(True)
    dialog._save_api_keys_only()
    assert store.load().allow_insecure_key_storage is True
    dialog.insecure_key_storage_checkbox.setChecked(False)
    dialog._save_api_keys_only()

    assert store.load().allow_insecure_key_storage is False, (
        "the insecure-storage choice could not be taken back"
    )
    dialog.deleteLater()
    _ = app


def test_a_key_save_does_not_claim_an_overlay_language_as_its_baseline():
    """What the key path records must be the widgets, not what it wrote.

    It writes no language at all: the value it persists is read back off the
    disk precisely so an overlay pick survives. Recording *that* as the
    baseline tells the next settings save that the combo has moved away from
    it, which turns the same untouched combo into a deliberate choice and
    reverts the overlay after all -- one save later than before.
    """
    dialog, store, app = _dialog_with_store(
        AppSettings(engine="deepgram", language_mode="auto")
    )
    # The overlay's Lang button picks German while the dialog is open.
    store._settings = dataclasses.replace(store._settings, language_mode="de")
    dialog.openai_key_edit.setText("sk-new")

    dialog._save_api_keys_only()
    dialog._save()

    assert store.load().language_mode == "de", (
        "the settings save after a key save reverted the overlay's pick"
    )
    dialog.deleteLater()
    _ = app


def test_a_key_save_after_a_settings_save_writes_no_merged_value_of_its_own():
    """Three writers, which is what separates the two snapshots.

    The key path replaces a handful of fields on a baseline and relies on
    everything else being equal to it, so that the merge counts those as no
    edit and leaves the file alone. Built on `_loaded_settings` that stops
    holding after one settings save: the snapshot then carries that save's
    merged 800 while the spin box shows 500, so a key save writes 800 over a
    limit a third window has since raised to 900 -- and re-records 800, which
    the next settings save reads as a 500-to-800 edit and trims to.
    """
    dialog, store, app = _dialog_with_store(AppSettings(history_max_items=500))
    history = _CountingHistoryStore(950)
    dialog._history_store = history
    store._settings = dataclasses.replace(store._settings, history_max_items=800)
    dialog.completion_beep_checkbox.setChecked(True)
    dialog._save()
    assert store.load().history_max_items == 800
    # A third window raises it again, after the settings save.
    store._settings = dataclasses.replace(store._settings, history_max_items=900)
    dialog.openai_key_edit.setText("sk-new")

    dialog._save_api_keys_only()

    assert store.load().history_max_items == 900, (
        "the key save wrote a limit it had inherited from the settings save"
    )
    assert history.trimmed_to == [], f"transcripts were trimmed: {history.trimmed_to}"
    dialog.deleteLater()
    _ = app


def test_switching_history_to_unlimited_is_not_a_pending_limit_edit():
    """A widget written programmatically is already saved, not a pending edit.

    Choosing "import all and set unlimited" persists the limit itself and moves
    the spin box to match. Leaving the edit baseline at the dialog-open number
    makes that box look edited to the next Save, which then writes it over
    whatever another window has since chosen. `_populate` and this are the only
    two places a widget moves without the user, so both keep the baseline in
    step.
    """
    dialog, store, app = _dialog_with_store(AppSettings(history_max_items=500))
    dialog._set_history_max_spin_value(0)
    assert dialog.history_max_spin.value() == 0
    # Another window then sets a limit of its own.
    store._settings = dataclasses.replace(store._settings, history_max_items=900)
    dialog.completion_beep_checkbox.setChecked(True)

    dialog._save()

    assert store.load().history_max_items == 900, (
        "the unlimited switch was replayed as an edit over a newer limit"
    )
    dialog.deleteLater()
    _ = app


def test_a_limit_the_user_really_changed_still_wins_and_still_trims(monkeypatch):
    """The merge must not swallow the edit it exists to isolate."""
    dialog, store, app = _dialog_with_store(AppSettings(history_max_items=500))
    history = _CountingHistoryStore(700)
    dialog._history_store = history
    store._settings = dataclasses.replace(store._settings, history_max_items=800)
    dialog.history_max_spin.setValue(600)
    # Lowering the limit below the stored count asks before deleting.
    asked: list[str] = []

    def _confirm(_parent, _title, text, *args, **kwargs):
        asked.append(text)
        return QtWidgets.QMessageBox.Yes

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", _confirm)

    dialog._save()

    assert len(asked) == 1

    assert store.saved is not None
    assert store.saved.history_max_items == 600
    assert history.trimmed_to == [600]
    dialog.deleteLater()
    _ = app


@pytest.mark.parametrize("append_during_confirmation", [True, False])
def test_settings_recheck_the_count_after_confirming_a_reduction(
    monkeypatch, tmp_path, append_during_confirmation
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history = TranscriptHistoryStore(tmp_path / "history.json")
    history.save([_history_entry(text) for text in ("one", "two", "three")])
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(AppSettings(history_max_items=20))
    dialog = SettingsDialog(
        settings_store=settings,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    dialog._history_store = history
    dialog.history_max_spin.setValue(2)

    def confirm(*_args):
        if append_during_confirmation:
            history.add_entry(
                _history_entry("finished during confirmation"), max_items=20
            )
        return QtWidgets.QMessageBox.Yes

    persist_keys = dialog._persist_provider_key_changes

    def save_keys():
        assert not append_during_confirmation
        history.add_entry(_history_entry("finished while saving keys"), max_items=20)
        return persist_keys()

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", confirm)
    monkeypatch.setattr(dialog, "_persist_provider_key_changes", save_keys)
    dialog._save()

    assert settings.load().history_max_items == 20
    assert history.count() == 4
    assert dialog.has_unsaved_changes()
    assert "History changed" in dialog._save_status_label.text()
    dialog.deleteLater()
    _ = app


@pytest.mark.parametrize("unreadable", [True, False])
@pytest.mark.parametrize("new_limit", [1, 30, 0, 20])
def test_settings_save_with_an_unavailable_history(
    monkeypatch, tmp_path, files_no_read_gets_past, unreadable, new_limit
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = SettingsStore(tmp_path / "settings.json")
    store.save(AppSettings(history_max_items=20, completion_beep_enabled=False))
    history = TranscriptHistoryStore(tmp_path / "history.json")
    history.save([_history_entry(text) for text in ("first", "second", "third")])
    intact = history.path.read_bytes()
    dialog = SettingsDialog(
        settings_store=store, secret_store=_FakeSecretStore(), app_logger=_FakeLogger()
    )
    dialog._history_store = history
    dialog._refresh_history_list(force=True)
    dialog.history_max_spin.setValue(new_limit)
    dialog.completion_beep_checkbox.setChecked(True)
    if unreadable:
        locked_paths = (history.path, backup_path(history.path))
    else:
        history.path.write_text(
            json.dumps([json.loads(intact)[0], {"text": None}]), encoding="utf-8"
        )
        locked_paths = ()

    with files_no_read_gets_past(*locked_paths):
        dialog._save()

    if not unreadable:
        assert backup_path(history.path).read_bytes() == intact
        history.path.write_bytes(intact)
    saved = store.load()
    assert history.add_entry(
        _history_entry("fourth"), max_items=saved.history_max_items
    )
    assert history.count() == 4
    if new_limit == 1:
        assert saved.history_max_items == 20
        assert dialog.has_unsaved_changes()
        reason = "could not be read" if unreadable else "partially damaged"
        assert reason in dialog._save_status_label.text()
    else:
        assert saved.history_max_items == new_limit
        assert saved.completion_beep_enabled
        assert dialog._save_status_label.text() == "✓ Settings saved"
    dialog.deleteLater()
    _ = app


def test_a_save_does_not_write_the_schema_version_back_down():
    """`schema_version` was the one widget-less field never read back.

    Its dataclass default is *this build's* `CURRENT_SCHEMA_VERSION`, so against
    a file written by a newer build it differed from the baseline, counted as an
    edit, and was applied onto what is on disk. `to_dict`'s `max(...)` only stops
    the number going below this build's, not above. Round-tripped through an
    older build, every migration keyed on `raw_schema_version <` re-fires --
    the silence-gate default flip among them, so a deliberately disabled gate
    turns itself back on.

    The untouched-Save assertion is the second half: a difference the dialog did
    not make also rewrote the file and emitted `settings_changed`, which costs
    four global hotkey re-registrations.
    """
    newer = CURRENT_SCHEMA_VERSION + 2
    dialog, store, app = _dialog_with_store(
        dataclasses.replace(AppSettings(), schema_version=newer)
    )
    emitted: list[int] = []
    dialog.settings_changed.connect(lambda: emitted.append(1))

    dialog._save()
    assert emitted == [], "an untouched Save rewrote a file it had only read"
    assert store.load().schema_version == newer

    dialog.completion_beep_checkbox.setChecked(True)
    dialog._save()

    assert store.saved is not None and store.saved.completion_beep_enabled is True
    assert store.load().schema_version == newer, (
        "a real edit still wrote the schema version back down"
    )
    dialog.deleteLater()
    _ = app


def test_the_history_tab_tells_the_controller_the_limit_it_just_wrote():
    """The standalone History dialog does; this path did not.

    `controller.add_transcript` trims to the controller's own `_settings`, not
    to the file, so after "import all and set unlimited" the next dictation
    trimmed the imported transcripts straight back out. Measured: 400 stored,
    500 imported, disk limit 0, controller limit still 500, 401 destroyed. The
    controller also writes its whole snapshot on an overlay opacity drag, so the
    stale limit went back into the file as well.
    """

    class _RecordingController:
        def __init__(self) -> None:
            self.limits: list[int] = []

        def set_history_max_items(self, value: int) -> None:
            self.limits.append(int(value))

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(AppSettings(history_max_items=500))
    controller = _RecordingController()
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=controller,
    )

    assert dialog._persist_history_limit_now(0) is True

    assert store.load().history_max_items == 0
    assert controller.limits == [0], (
        "the controller kept the pre-import limit and would trim to it"
    )
    dialog.deleteLater()
    _ = app


def test_a_failed_limit_write_does_not_tell_the_controller_it_succeeded(monkeypatch):
    """The notification belongs after the write, not beside it.

    Told first, the controller would trim to a limit that is not on disk, and
    the next reload would put it straight back -- deleting transcripts for a
    setting the user never got.
    """

    class _FailingStore(_FakeSettingsStore):
        def save(self, settings):
            raise OSError("disk full")

    class _RecordingController:
        def __init__(self) -> None:
            self.limits: list[int] = []

        def set_history_max_items(self, value: int) -> None:
            self.limits.append(int(value))

    warned: list[str] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        lambda _parent, _title, text, *args, **kwargs: warned.append(text),
    )
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    controller = _RecordingController()
    dialog = SettingsDialog(
        settings_store=_FailingStore(AppSettings(history_max_items=500)),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
        controller=controller,
    )

    assert dialog._persist_history_limit_now(0) is False

    assert warned, "the failure was not reported"
    assert controller.limits == [], (
        "the controller was told about a limit that was never written"
    )
    dialog.deleteLater()
    _ = app


def _dialog_with_its_scan_settled(monkeypatch, scanned: list[str]):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models",
        lambda model_dir: scanned.append(model_dir) or [],
    )
    dialog = SettingsDialog(
        settings_store=_FakeSettingsStore(AppSettings()),
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    deadline = time.monotonic() + 10.0
    while (
        dialog._active_local_model_scan_thread is not None
        and time.monotonic() < deadline
    ):
        app.processEvents()
        time.sleep(0.01)
    assert dialog._active_local_model_scan_thread is None
    return dialog, app


def test_an_inventory_scan_cannot_keep_a_disposed_dialog_alive(monkeypatch):
    dialog, app = _dialog_with_its_scan_settled(monkeypatch, [])
    started = threading.Event()
    resume = threading.Event()

    def scan(_folder):
        started.set()
        resume.wait(20)
        return []

    monkeypatch.setattr("stt_app.settings_dialog._scan_cached_models", scan)
    dialog._request_local_model_scan(force=True)
    worker = dialog._active_local_model_scan_thread
    try:
        assert started.wait(5)
        reference = weakref.ref(dialog)
        dialog.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(dialog, QtCore.QEvent.DeferredDelete)
        del dialog
        gc.collect()
        assert reference() is None
    finally:
        resume.set()
        worker.join(timeout=5)
        app.processEvents()
    assert not worker.is_alive()


def _post_from_a_worker(dialog, emit) -> threading.Thread:
    """Emit a dialog signal from another thread, so the slot is posted and
    nothing has delivered it yet -- exactly the state at `aboutToQuit`."""
    emitted = threading.Event()

    def _worker() -> None:
        emit()
        emitted.set()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    assert emitted.wait(5.0)
    thread.join(5.0)
    return thread


def test_shutdown_delivers_a_finished_download_without_starting_a_scan(
    monkeypatch,
):
    """`sendPostedEvents` in `shutdown()` delivers the download queue's
    finished signal, whose slot refreshes the inventory -- and the scan that
    asked for started a worker thread and a child process from `aboutToQuit`,
    with nothing left to join either (measured: the scan subprocess launched
    after `shutdown()` had returned)."""
    scanned: list[str] = []
    dialog, app = _dialog_with_its_scan_settled(monkeypatch, scanned)
    scanned.clear()
    token = dialog._local_model_download_worker_token
    dialog._active_local_model_download_thread = _post_from_a_worker(
        dialog,
        lambda: dialog.local_model_download_finished.emit(
            token, True, "Downloaded: large-v3"
        ),
    )

    # No event-loop pass: the slot is still posted, exactly as at `aboutToQuit`.
    dialog.shutdown()

    # The slot ran (it clears the worker), and asked for no scan.
    assert dialog._active_local_model_download_thread is None
    assert dialog._active_local_model_scan_thread is None
    assert dialog._local_model_scan_pending is False
    assert scanned == []
    _ = app


@pytest.mark.parametrize(
    "result",
    [
        UpdateCheckResult(
            current_version="0.4.0",
            latest_version="0.5.0",
            latest_tag="v0.5.0",
            update_available=True,
            release_url="https://github.com/qwertz92/stt_app/releases/tag/v0.5.0",
        ),
        UpdateCheckResult(
            current_version="0.4.0",
            error="Update check failed: proxy refused the connection.",
        ),
    ],
    ids=["update available", "check failed"],
)
def test_shutdown_delivers_an_update_result_without_a_dialog(monkeypatch, result):
    """The update-check thread is not one `shutdown()` joins, so its posted
    slot was delivered by `sendPostedEvents` -- and it ends in a modal
    `QMessageBox.exec()`, which held `aboutToQuit` until the box was closed
    (measured: 0.42 s inside `shutdown()` with a timer closing it; for a user
    the quit waits on a dialog about updates)."""
    shown: list[str] = []
    monkeypatch.setattr(
        "stt_app.settings_dialog.show_update_available_dialog",
        lambda result, *, parent=None: shown.append("available"),
    )
    monkeypatch.setattr(
        "stt_app.settings_dialog.show_update_status_dialog",
        lambda **kwargs: shown.append("status"),
    )
    dialog, app = _dialog_with_its_scan_settled(monkeypatch, [])
    dialog.check_updates_button.setEnabled(False)
    dialog._active_update_check_thread = _post_from_a_worker(
        dialog, lambda: dialog.update_check_finished.emit(result)
    )

    dialog.shutdown()

    # The slot ran (it clears the worker and re-enables the button).
    assert dialog._active_update_check_thread is None
    assert dialog.check_updates_button.isEnabled() is True
    assert shown == []
    _ = app


def _funasr_dialog_with_a_saved_language_it_dropped():
    store = _FakeSettingsStore(AppSettings(engine="funasr", language_mode="yue"))
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    return store, dialog


def test_an_untouched_save_keeps_a_language_the_engine_does_not_offer():
    # Fun-ASR dropped Cantonese (2026-11-24): the combo shows Auto for it, which
    # must not be written back, or the language is lost for every other engine.
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store, dialog = _funasr_dialog_with_a_saved_language_it_dropped()
    assert dialog.language_combo.currentData() == "auto"

    dialog._save()

    assert store.saved is None or store.saved.language_mode == "yue"
    assert store.load().language_mode == "yue"
    _ = app


def test_repeated_unrelated_saves_keep_the_latest_overlay_language():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store, dialog = _funasr_dialog_with_a_saved_language_it_dropped()
    assert dialog.language_combo.currentData() == "auto"
    for index, language in enumerate(("yue", "de", "en")):
        store._settings = dataclasses.replace(store._settings, language_mode=language)
        dialog.vad_checkbox.setChecked(not dialog.vad_checkbox.isChecked())
        dialog._save()
        assert store.load().language_mode == language, index
    _ = app


def test_activating_the_shown_fallback_is_an_explicit_language_edit():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store, dialog = _funasr_dialog_with_a_saved_language_it_dropped()
    assert not dialog.has_unsaved_changes()

    dialog.language_combo.activated.emit(dialog.language_combo.currentIndex())

    assert dialog.has_unsaved_changes()
    dialog._save()
    assert store.load().language_mode == "auto"
    _ = app


def test_an_engine_that_offers_the_saved_language_shows_it_again():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    _store, dialog = _funasr_dialog_with_a_saved_language_it_dropped()

    dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("assemblyai"))

    assert dialog.language_combo.currentData() == "yue"
    _ = app


def test_a_language_the_user_picks_replaces_the_remembered_one():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store, dialog = _funasr_dialog_with_a_saved_language_it_dropped()

    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("de"))
    dialog._save()

    assert store.saved is not None and store.saved.language_mode == "de"
    _ = app


@pytest.mark.parametrize(
    ("engine", "model_size", "expected"),
    [
        ("local", NEMOTRON_MODEL_SIZE, "Streaming"),
        ("local", "large-v3", "Streaming (Experimental)"),
        ("local", "large-v3-turbo", "Streaming (Experimental)"),
        ("assemblyai", "", "Streaming (Experimental)"),
        ("deepgram", "", "Streaming (Experimental)"),
        ("elevenlabs", "", "Streaming (Experimental)"),
        ("soniox", "", "Streaming (Experimental)"),
    ],
)
def test_the_streaming_label_says_experimental_only_where_it_is_true(
    engine, model_size, expected
):
    """Measured 2026-11-25: Nemotron streaming reaches its batch word error
    rate; faster-whisper's rolling window does not and the cloud engines were
    not measured. The stored value stays "streaming"."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(AppSettings(engine=engine, model_size=model_size))

    index = dialog.mode_combo.findData("streaming")
    assert dialog.mode_combo.itemText(index) == expected
    assert (
        dialog.mode_combo.itemText(dialog.mode_combo.findData("batch"))
        == "Batch (default)"
    )
    _ = app


def test_the_streaming_label_follows_the_selected_engine_and_model():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(AppSettings(engine="local", model_size="large-v3"))
    index = dialog.mode_combo.findData("streaming")
    assert dialog.mode_combo.itemText(index) == "Streaming (Experimental)"

    dialog.model_combo.setCurrentIndex(dialog.model_combo.findData(NEMOTRON_MODEL_SIZE))
    assert dialog.mode_combo.itemText(index) == "Streaming"

    dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("deepgram"))
    assert dialog.mode_combo.itemText(index) == "Streaming (Experimental)"
    assert dialog.mode_combo.itemData(index) == "streaming"
    _ = app


def test_the_mode_picker_keeps_its_width_when_the_label_changes():
    """The combo is sized once, on first show, from its items: a shorter text
    must not shrink it and the longer one must not widen it."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = _dialog_for(
        AppSettings(engine="local", model_size=NEMOTRON_MODEL_SIZE, mode="streaming")
    )
    dialog.show()
    app.processEvents()
    index = dialog.mode_combo.findData("streaming")
    try:
        short = (dialog.mode_combo.itemText(index), dialog.mode_combo.width())
        dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("deepgram"))
        app.processEvents()
        long = (dialog.mode_combo.itemText(index), dialog.mode_combo.width())
        assert short[0] == "Streaming"
        assert long[0] == "Streaming (Experimental)"
        assert short[1] == long[1], (short, long)
        # The widest label fits without eliding.
        assert dialog.mode_combo.fontMetrics().horizontalAdvance(long[0]) < long[1]
    finally:
        dialog.close()
        app.processEvents()
