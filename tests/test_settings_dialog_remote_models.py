"""The Transcription tab's model row for a cloud engine with a roster: a typed
model id, the vendor's model list behind Refresh, and the one line an engine
without a list gets instead of the button."""

from __future__ import annotations

import threading

import pytest
from PySide6 import QtCore, QtWidgets
from test_settings_dialog_connection import (
    _FakeLogger,
    _FakeSecretStore,
    _FakeSettingsStore,
    _ImmediateThread,
)

from stt_app.config import (
    DEFAULT_GROQ_MODEL,
    DEFAULT_REMOTE_MODELS,
    REMOTE_MODEL_LIST_ENGINES,
    REMOTE_MODEL_ROSTERS,
)
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_dialog_helpers import UNTESTED_MODEL_SUFFIX
from stt_app.settings_store import AppSettings
from stt_app.transcriber import model_listing
from stt_app.transcriber.base import TranscriptionError

_KEYS = {engine: f"{engine}-key" for engine in REMOTE_MODEL_ROSTERS}


def _dialog(settings: AppSettings, secrets: dict[str, str] | None = None):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(settings)
    secret_store = _FakeSecretStore(_KEYS if secrets is None else secrets)
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=secret_store,
        app_logger=_FakeLogger(),
    )
    return dialog, store, secret_store


def _items(dialog: SettingsDialog) -> list[tuple[str, str]]:
    combo = dialog.remote_model_combo
    return [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]


def _type(dialog: SettingsDialog, text: str) -> None:
    line_edit = dialog.remote_model_combo.lineEdit()
    line_edit.setText(text)
    line_edit.textEdited.emit(text)


def _note(dialog: SettingsDialog) -> str:
    return dialog.remote_model_note_label.text()


def _note_is_red(dialog: SettingsDialog) -> bool:
    return "#b71c1c" in dialog.remote_model_note_label.styleSheet()


@pytest.fixture
def no_listing(monkeypatch):
    """Any call of the vendor listing fails the test: it runs only on Refresh."""

    def _refuse(*_args, **_kwargs):
        raise AssertionError("a model list was fetched without a click")

    monkeypatch.setattr(model_listing, "list_engine_models", _refuse)


def test_a_typed_id_is_kept_saved_and_offered_again_with_its_note(no_listing):
    dialog, store, _secrets = _dialog(AppSettings(engine="groq"))
    try:
        assert dialog.remote_model_combo.isEditable()
        _type(dialog, "whisper-large-v4")

        assert "not tested with this app version" in _note(dialog)
        assert "sent as typed" in _note(dialog)
        assert dialog.has_unsaved_changes()
        dialog._save()
        assert store.saved is not None
        assert store.saved.groq_model == "whisper-large-v4"
    finally:
        dialog.deleteLater()

    reopened, _store, _secrets = _dialog(store.saved)
    try:
        assert reopened.remote_model_combo.currentData() == "whisper-large-v4"
        assert (
            "whisper-large-v4",
            f"whisper-large-v4 ({UNTESTED_MODEL_SUFFIX})",
        ) in _items(reopened)
        assert "not tested with this app version" in _note(reopened)
        assert not reopened.has_unsaved_changes()
    finally:
        reopened.deleteLater()


def test_typing_a_listed_entry_selects_it_rather_than_a_typed_id(no_listing):
    dialog, _store, _secrets = _dialog(AppSettings(engine="openai"))
    try:
        value, caption = _items(dialog)[0]
        _type(dialog, caption)

        assert dialog._remote_model_values["openai"] == value
        assert "not tested" not in _note(dialog)
    finally:
        dialog.deleteLater()


def test_a_typed_id_is_not_lower_cased_or_corrected(no_listing):
    dialog, store, _secrets = _dialog(AppSettings(engine="azure"))
    try:
        _type(dialog, "  MAI-Transcribe-2.5 ")
        dialog._save()
        assert store.saved is not None
        assert store.saved.azure_speech_model == "MAI-Transcribe-2.5"
    finally:
        dialog.deleteLater()


def test_refresh_offers_new_ids_as_untested_and_selects_nothing(monkeypatch):
    calls: list[tuple] = []

    def _list(engine, api_key, *, region=""):
        calls.append((engine, api_key, region))
        return (DEFAULT_GROQ_MODEL, "whisper-large-v4")

    monkeypatch.setattr(model_listing, "list_engine_models", _list)
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    dialog, store, secrets = _dialog(AppSettings(engine="groq"))
    try:
        assert not dialog.fetch_models_button.isHidden()
        dialog._fetch_models()

        assert calls == [("groq", "groq-key", "")]
        assert dialog.remote_model_combo.currentData() == DEFAULT_GROQ_MODEL
        assert (
            "whisper-large-v4",
            f"whisper-large-v4 ({UNTESTED_MODEL_SUFFIX})",
        ) in _items(dialog)
        assert "Groq lists 2 speech models; 1 new" in _note(dialog)
        assert "Your choice is unchanged" in _note(dialog)
        assert not _note_is_red(dialog)
        assert dialog.fetch_models_button.isEnabled()
        assert dialog.has_unsaved_changes()

        dialog._save()
        assert store.saved is not None
        assert store.saved.groq_model == DEFAULT_GROQ_MODEL
        assert store.saved.discovered_models == {
            "groq": (DEFAULT_GROQ_MODEL, "whisper-large-v4")
        }
        # A listing reads the key; it never writes one.
        assert secrets.set_calls == []
    finally:
        dialog.deleteLater()


def test_a_failed_refresh_is_shown_there_and_keeps_the_stored_list(monkeypatch):
    def _list(engine, api_key, *, region=""):
        raise TranscriptionError("Groq model list: the API key was refused (HTTP 401).")

    monkeypatch.setattr(model_listing, "list_engine_models", _list)
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    dialog, _store, _secrets = _dialog(
        AppSettings(engine="groq", discovered_models={"groq": ("whisper-x",)})
    )
    try:
        dialog._fetch_models()

        assert "Could not list Groq's models" in _note(dialog)
        assert "refused (HTTP 401)" in _note(dialog)
        assert _note_is_red(dialog)
        assert dialog._discovered_models == {"groq": ("whisper-x",)}
        assert "whisper-x" in [value for value, _caption in _items(dialog)]
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_an_empty_refresh_keeps_the_stored_list(monkeypatch):
    monkeypatch.setattr(
        model_listing, "list_engine_models", lambda *_args, **_kwargs: ()
    )
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    dialog, _store, _secrets = _dialog(
        AppSettings(engine="mistral", discovered_models={"mistral": ("voxtral-x",)})
    )
    try:
        dialog._fetch_models()

        assert "listed no speech-to-text models" in _note(dialog)
        assert "The 1 listed before are kept" in _note(dialog)
        assert _note_is_red(dialog)
        assert dialog._discovered_models == {"mistral": ("voxtral-x",)}
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_soniox_lists_from_the_region_shown(monkeypatch):
    calls: list[tuple] = []

    def _list(engine, api_key, *, region=""):
        calls.append((engine, region))
        return ("stt-async-v6",)

    monkeypatch.setattr(model_listing, "list_engine_models", _list)
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    dialog, _store, _secrets = _dialog(AppSettings(engine="soniox", soniox_region="eu"))
    try:
        dialog._fetch_models()
        assert calls == [("soniox", "eu")]
        assert "all known to this app version" in _note(dialog)
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize(
    "engine",
    [
        engine
        for engine in REMOTE_MODEL_ROSTERS
        if engine not in REMOTE_MODEL_LIST_ENGINES
    ],
)
def test_an_engine_without_a_vendor_list_says_so_instead_of_a_button(
    engine, no_listing
):
    dialog, _store, _secrets = _dialog(
        AppSettings(
            engine=engine,
            azure_endpoint="https://example.cognitiveservices.azure.com",
        )
    )
    try:
        assert dialog.fetch_models_button.isHidden()
        assert dialog.remote_model_combo.isEditable()
        assert "publishes no model list; a new model id can be typed" in _note(dialog)
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("engine", REMOTE_MODEL_LIST_ENGINES)
def test_an_engine_with_a_vendor_list_shows_refresh(engine, no_listing):
    dialog, _store, _secrets = _dialog(AppSettings(engine=engine))
    try:
        assert not dialog.fetch_models_button.isHidden()
        tooltip = dialog.fetch_models_button.toolTip()
        assert f"Ask {dialog._provider_label(engine)} which" in tooltip
        assert "your choice stays as it is" in tooltip
    finally:
        dialog.deleteLater()


def test_soniox_streaming_names_its_fixed_model_over_a_typed_batch_id(no_listing):
    dialog, _store, _secrets = _dialog(
        AppSettings(engine="soniox", mode="streaming", soniox_model="stt-async-v7")
    )
    try:
        assert "Streaming always uses stt-rt-v6" in _note(dialog)
        dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("batch"))
        assert "not tested with this app version" in _note(dialog)
    finally:
        dialog.deleteLater()


def test_the_typed_id_note_fits_its_two_lines_at_the_minimum_width(no_listing):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog, _store, _secrets = _dialog(
        AppSettings(azure_endpoint="https://example.cognitiveservices.azure.com")
    )
    try:
        dialog.show()
        app.processEvents()
        dialog.resize(dialog.minimumWidth(), dialog.height())
        app.processEvents()
        for engine in REMOTE_MODEL_ROSTERS:
            dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData(engine))
            app.processEvents()
            _type(dialog, f"{DEFAULT_REMOTE_MODELS[engine]}-next")
            app.processEvents()
            label = dialog.remote_model_note_label
            assert "not tested" in label.text(), engine
            required = (
                label.fontMetrics()
                .boundingRect(
                    QtCore.QRect(0, 0, label.width(), 1000),
                    QtCore.Qt.TextWordWrap,
                    label.text(),
                )
                .height()
            )
            assert required <= label.height(), (engine, label.text())
    finally:
        dialog.close()
        dialog.deleteLater()
