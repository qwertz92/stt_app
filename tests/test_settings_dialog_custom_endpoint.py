"""The Custom endpoint's settings: the Providers tab's group, the editable
model row and the Refresh worker with its saved model list."""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest
from PySide6 import QtCore, QtTest, QtWidgets
from test_settings_dialog_connection import (
    _FakeLogger,
    _FakeSecretStore,
    _FakeSettingsStore,
    _ImmediateThread,
)

from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_store import AppSettings
from stt_app.transcriber import custom_endpoint_provider
from stt_app.transcriber.custom_endpoint_provider import CustomEndpointModel
from stt_app.transcriber.factory import create_transcriber

_STORED = AppSettings(
    engine="custom",
    custom_endpoint="https://llm-gateway.example.com/v1",
    custom_model="whisper-1",
    custom_api_mode="chat",
    custom_key_command="token-helper --print",
)


def _dialog(settings: AppSettings = _STORED, secrets: dict[str, str] | None = None):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = _FakeSettingsStore(settings)
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(secrets),
        app_logger=_FakeLogger(),
    )
    return dialog, store


def _fetch_and_deliver(dialog: SettingsDialog) -> None:
    dialog._fetch_models()
    # The worker reports through a `GuiThreadReporter`, queued to the GUI
    # thread even when it ran inline.
    QtWidgets.QApplication.processEvents()


def test_the_fields_are_populated_and_the_model_row_is_editable():
    dialog, _store = _dialog()
    try:
        assert dialog.custom_endpoint_edit.text() == _STORED.custom_endpoint
        assert dialog.custom_key_command_edit.text() == _STORED.custom_key_command
        assert dialog.custom_api_mode_combo.currentData() == "chat"
        assert dialog.remote_model_combo.isEditable()
        assert dialog.remote_model_combo.currentText() == "whisper-1"
        assert not dialog.fetch_models_button.isHidden()
        # The key command alone makes the endpoint testable.
        assert dialog._provider_test_buttons["custom"].isEnabled()

        # A roster engine takes a typed id too; its vendor lists models.
        dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("openai"))
        assert dialog.remote_model_combo.isEditable()
        assert not dialog.fetch_models_button.isHidden()
        # AssemblyAI publishes no list: no Refresh button.
        dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("assemblyai"))
        assert dialog.remote_model_combo.isEditable()
        assert dialog.fetch_models_button.isHidden()
    finally:
        dialog.deleteLater()


def test_a_typed_model_and_the_api_keys_fields_are_saved():
    dialog, store = _dialog()
    try:
        dialog.remote_model_combo.lineEdit().clear()
        dialog.remote_model_combo.lineEdit().textEdited.emit("gemini-2.5-flash")
        dialog.custom_endpoint_edit.setText("http://localhost:8000/v1 ")
        dialog.custom_key_command_edit.setText("")
        dialog.custom_api_mode_combo.setCurrentIndex(
            dialog.custom_api_mode_combo.findData("transcriptions")
        )
        assert dialog.has_unsaved_changes()

        dialog._save()

        saved = store.saved
        assert saved is not None
        assert saved.custom_model == "gemini-2.5-flash"
        assert saved.custom_endpoint == "http://localhost:8000/v1"
        assert saved.custom_key_command == ""
        assert saved.custom_api_mode == "transcriptions"
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_the_key_command_alone_makes_the_provider_configured():
    dialog, _store = _dialog()
    try:
        assert "custom" in dialog._providers_for_connection_target("all-configured")
        assert dialog._import_engine_credential_issue("custom") is None
        dialog.custom_key_command_edit.setText("")
        assert "custom" not in dialog._providers_for_connection_target("all-configured")
    finally:
        dialog.deleteLater()


def test_endpoint_changed_during_test_all_keeps_the_other_providers_failure(
    monkeypatch,
):
    dialog, _store = _dialog(secrets={"openai": "synthetic-key"})
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(dialog, "_run_connection_test_worker", lambda *_: None)
    try:
        dialog._test_connection("all-configured")
        test_id = dialog._connection_test_id
        assert set(dialog._connection_test_snapshots) == {"openai", "custom"}
        dialog.custom_key_command_edit.setText("different-command")
        dialog._connection_test_details[test_id] = {
            "openai": (False, "HTTP 401"),
            "custom": (True, "Passed"),
        }
        dialog._on_connection_test_finished(test_id, False, "1/2 tests passed.")
        feedback = dialog.test_conn_result.text()
        assert "OpenAI" in feedback and "HTTP 401" in feedback
        assert "changed" in feedback.lower() and "1/2" not in feedback
    finally:
        dialog.deleteLater()


def test_skipped_custom_keeps_counts_for_multiple_provider_tests(monkeypatch):
    dialog, _store = _dialog(
        secrets={"openai": "synthetic-key", "deepgram": "synthetic-key"}
    )
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(dialog, "_run_connection_test_worker", lambda *_: None)
    try:
        dialog.custom_endpoint_edit.setText("https://different.example/v1")
        dialog._test_connection("all-configured")
        test_id = dialog._connection_test_id
        dialog._connection_test_details[test_id] = {
            "openai": (True, "Passed"),
            "deepgram": (False, "HTTP 401"),
        }
        dialog._on_connection_test_finished(test_id, False, "1/2 tests passed.")
        feedback = dialog.test_conn_result.text()
        assert (
            "1/2" in feedback
            and "Deepgram" in feedback
            and "Custom skipped" in feedback
        )
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("resolved", [False, True])
def test_custom_skip_keeps_the_other_providers_failure(monkeypatch, resolved):
    dialog, _store = _dialog(secrets={"openai": "synthetic-key"})
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(dialog, "_run_connection_test_worker", lambda *_: None)
    try:
        dialog.custom_endpoint_edit.setText("https://different.example/v1")
        dialog._test_connection("all-configured")
        test_id = dialog._connection_test_id
        if resolved:
            dialog.custom_key_command_edit.clear()
        dialog._connection_test_details[test_id] = {"openai": (False, "HTTP 401")}
        dialog._on_connection_test_finished(test_id, False, "HTTP 401")
        feedback = dialog.test_conn_result.text()
        assert "OpenAI" in feedback and "HTTP 401" in feedback
        assert "Custom skipped" in feedback
        assert ("Re-enter or clear" in feedback) is not resolved
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_an_untouched_command_is_not_reused_at_an_edited_endpoint(
    monkeypatch, tmp_path, save_method
):
    dialog, store = _dialog(secrets={"openai": "synthetic-key"})
    seen_tests = []
    seen_imports = []

    def capture_import(_path, settings, **_kwargs):
        seen_imports.append(settings)
        return True, "synthetic transcript"

    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(
        dialog,
        "_run_connection_test_worker",
        lambda _, snapshots: seen_tests.append(snapshots),
    )
    monkeypatch.setattr(dialog, "_transcribe_import_file", capture_import)
    try:
        edited_endpoint = "https://different.example/v1"
        dialog.custom_endpoint_edit.setText(edited_endpoint)

        dialog._test_connection("custom")
        assert seen_tests == []
        assert "Re-enter or clear Key Command" in dialog.test_conn_result.text()
        dialog._test_connection("all-configured")
        assert list(seen_tests[0]) == ["openai"]
        dialog._connection_test_details[dialog._connection_test_id] = {
            "openai": (True, "Passed")
        }
        dialog._on_connection_test_finished(dialog._connection_test_id, True, "Passed")
        assert "1/1" in dialog.test_conn_result.text()
        assert "Custom skipped" in dialog.test_conn_result.text()
        assert "Re-enter or clear Key Command" in dialog.test_conn_result.text()

        clip = tmp_path / "clip.wav"
        clip.write_bytes(b"RIFF test")
        dialog.import_engine_combo.setCurrentIndex(
            dialog.import_engine_combo.findData("custom")
        )
        dialog._start_import_transcription(str(clip))
        assert seen_imports == []
        assert (
            "Re-enter or clear Key Command" in dialog.import_result_text.toPlainText()
        )

        getattr(dialog, save_method)()
        assert store.saved is None
        assert "Re-enter or clear Key Command" in dialog.key_storage_status_label.text()

        # Re-entering the same visible command is an explicit choice for B.
        dialog.custom_key_command_edit.selectAll()
        QtTest.QTest.keyClicks(
            dialog.custom_key_command_edit, _STORED.custom_key_command
        )
        dialog._test_connection("custom")
        assert seen_tests[-1]["custom"].custom_key_command == _STORED.custom_key_command
        dialog._end_connection_test()
        dialog._start_import_transcription(str(clip))
        assert seen_imports[0].custom_endpoint == edited_endpoint
        assert seen_imports[0].custom_key_command == _STORED.custom_key_command

        getattr(dialog, save_method)()
        assert store.saved is not None
        assert store.saved.custom_endpoint == edited_endpoint
        assert store.saved.custom_key_command == _STORED.custom_key_command
        runtime = create_transcriber(store.saved)
        assert runtime._base_url == edited_endpoint
        assert runtime._key_command == _STORED.custom_key_command
    finally:
        dialog.deleteLater()


def test_a_merge_does_not_move_a_concurrently_changed_command():
    dialog, store = _dialog()
    try:
        edited_endpoint = "https://different.example/v1"
        dialog.custom_endpoint_edit.setText(edited_endpoint)
        dialog.custom_key_command_edit.clear()
        dialog.custom_key_command_edit.setText(_STORED.custom_key_command)
        concurrent = replace(_STORED, custom_key_command="different-helper --test")
        store.save(concurrent)
        dialog._save_api_keys_only()

        assert store.load() == concurrent
        assert (
            "Review the saved Base URL and Key Command"
            in dialog.key_storage_status_label.text()
        )
    finally:
        dialog.deleteLater()


def test_command_approval_uses_the_normalized_url_and_stays_at_that_url():
    dialog, _store = _dialog()
    try:
        dialog.custom_endpoint_edit.setText(_STORED.custom_endpoint + "/models")
        assert dialog._import_engine_credential_issue("custom") is None

        dialog.custom_endpoint_edit.setText("https://another.example/v1")
        dialog.custom_key_command_edit.setText("different-helper --test")
        assert dialog._import_engine_credential_issue("custom") is None

        dialog.custom_endpoint_edit.setText("https://third.example/v1")
        assert (
            "Re-enter or clear Key Command"
            in dialog._import_engine_credential_issue("custom")
        )
    finally:
        dialog.deleteLater()


def test_whitespace_does_not_approve_a_key_command_at_a_new_url():
    dialog, _store = _dialog()
    try:
        command = dialog.custom_key_command_edit
        dialog.custom_endpoint_edit.setText("https://another.example/v1")
        command.end(False)
        QtTest.QTest.keyClicks(command, " ")
        assert "Re-enter or clear Key Command" in (
            dialog._import_engine_credential_issue("custom") or ""
        )

        command.clear()
        QtTest.QTest.keyClicks(command, _STORED.custom_key_command)
        assert dialog._import_engine_credential_issue("custom") is None

        dialog.custom_endpoint_edit.setText("https://third.example/v1")
        command.end(False)
        QtTest.QTest.keyClicks(command, " ")
        assert "Re-enter or clear Key Command" in (
            dialog._import_engine_credential_issue("custom") or ""
        )

        command.setText("different-helper --test")
        assert dialog._import_engine_credential_issue("custom") is None
    finally:
        dialog.deleteLater()


def test_fetch_models_fills_the_combo_from_the_typed_fields(monkeypatch):
    seen: list[dict] = []

    class _FakeTranscriber:
        def __init__(self, **kwargs):
            seen.append(kwargs)

        def list_models(self):
            return [
                CustomEndpointModel("gemini-2.5-flash", "chat"),
                CustomEndpointModel("whisper-1", "audio_transcription"),
            ]

    monkeypatch.setattr(
        custom_endpoint_provider, "CustomEndpointTranscriber", _FakeTranscriber
    )
    dialog, store = _dialog(secrets={"custom": "stored-key"})
    try:
        dialog.custom_endpoint_edit.setText("http://localhost:8000/v1")
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)

        _fetch_and_deliver(dialog)
        assert seen == []
        assert "Re-enter or clear Key Command" in dialog.remote_model_note_label.text()

        dialog.custom_key_command_edit.setText("new-helper --print")
        _fetch_and_deliver(dialog)

        assert seen == [
            {
                "api_key": "",
                "endpoint": "http://localhost:8000/v1",
                "api_mode": "chat",
                "key_command": "new-helper --print",
            }
        ]
        items = [
            dialog.remote_model_combo.itemData(index)
            for index in range(dialog.remote_model_combo.count())
        ]
        assert items == ["whisper-1", "gemini-2.5-flash"]
        # The typed model is kept.
        assert dialog.remote_model_combo.currentText() == "whisper-1"
        assert "offers 2 models" in dialog.remote_model_note_label.text()
        assert dialog.fetch_models_button.isEnabled()
        assert dialog._background_work_active() is False
        # The list is saved with the settings, in the endpoint's order, so
        # the combo offers it again after a restart.
        assert dialog.has_unsaved_changes()
        dialog._save()
        assert store.saved is not None
        assert store.saved.custom_model == "whisper-1"
        assert store.saved.custom_models == ("gemini-2.5-flash", "whisper-1")
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_the_saved_model_list_is_offered_after_a_restart():
    dialog, store = _dialog(
        AppSettings(
            engine="custom",
            custom_endpoint="http://localhost:8000/v1",
            custom_model="whisper-1",
            custom_models=("whisper-1", "gemini-2.5-flash"),
            custom_models_endpoint="http://localhost:8000/v1",
            # A way to a key, so the note is not the missing-key warning.
            custom_key_command="print-token",
        )
    )
    try:
        combo = dialog.remote_model_combo
        assert [combo.itemData(i) for i in range(combo.count())] == [
            "whisper-1",
            "gemini-2.5-flash",
        ]
        assert "2 models listed at the last Refresh" in (
            dialog.remote_model_note_label.text()
        )
        assert not dialog.has_unsaved_changes()
        dialog._save()
        assert store.saved is None, "an untouched Save rewrote the file"
    finally:
        dialog.deleteLater()


def test_a_refresh_that_changed_the_list_is_an_unsaved_change(monkeypatch):
    """Discarding it puts the saved list back; Save is what writes it."""

    class _FakeTranscriber:
        def __init__(self, **_kwargs):
            pass

        def list_models(self):
            return [CustomEndpointModel("new-model", "audio_transcription")]

    monkeypatch.setattr(
        custom_endpoint_provider, "CustomEndpointTranscriber", _FakeTranscriber
    )
    saved_list = ("whisper-1",)
    dialog, store = _dialog(
        AppSettings(
            engine="custom",
            custom_endpoint="http://x/v1",
            custom_model="whisper-1",
            custom_models=saved_list,
            custom_models_endpoint="http://x/v1",
        ),
        secrets={"custom": "k"},
    )
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)
        _fetch_and_deliver(dialog)
        assert dialog._custom_fetched_models == ("new-model",)
        assert dialog.has_unsaved_changes()

        dialog._discard_unsaved_edits_while_busy()

        assert dialog._custom_fetched_models == saved_list
        assert not dialog.has_unsaved_changes()
        assert store.saved is None
    finally:
        dialog.deleteLater()


def test_picking_the_current_list_entry_after_typing_replaces_the_typed_text(
    monkeypatch,
):
    """Qt only rewrites the line edit when the picked entry is the current one.

    With the index unchanged neither `textEdited` nor `currentIndexChanged`
    fires, so the field read "B" while the typed "foo" was still what Save
    wrote. Driven with real keystrokes and a real click on the popup.
    """

    class _FakeTranscriber:
        def __init__(self, **_kwargs):
            pass

        def list_models(self):
            return [
                CustomEndpointModel("A", "chat"),
                CustomEndpointModel("B", "chat"),
            ]

    monkeypatch.setattr(
        custom_endpoint_provider, "CustomEndpointTranscriber", _FakeTranscriber
    )
    app = QtWidgets.QApplication.instance()
    assert app is not None
    # The list the fetch returns is already the saved one, so the pick below
    # is the only thing that could make the dialog unsaved.
    dialog, store = _dialog(
        AppSettings(
            engine="custom",
            custom_endpoint="http://x/v1",
            custom_model="B",
            custom_models=("A", "B"),
            custom_models_endpoint="http://x/v1",
        )
    )
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)
        _fetch_and_deliver(dialog)
        combo = dialog.remote_model_combo
        assert [combo.itemData(i) for i in range(combo.count())] == ["B", "A"]
        dialog.show()
        for _ in range(3):
            app.processEvents()

        line_edit = combo.lineEdit()
        line_edit.selectAll()
        QtTest.QTest.keyClicks(line_edit, "foo")
        assert line_edit.text() == "foo"
        assert dialog._remote_model_values["custom"] == "foo"
        assert combo.currentIndex() == 0

        combo.showPopup()
        for _ in range(3):
            app.processEvents()
        view = combo.view()
        rect = view.visualRect(view.model().index(0, 0))
        QtTest.QTest.mouseClick(
            view.viewport(), QtCore.Qt.LeftButton, pos=rect.center()
        )
        for _ in range(3):
            app.processEvents()

        assert line_edit.text() == "B"
        # What Save would write follows the field, and "B" is what is stored.
        assert dialog._remote_model_values["custom"] == "B"
        assert not dialog.has_unsaved_changes()
        dialog._save()
        assert store.saved is None
    finally:
        dialog.close()
        dialog.deleteLater()


def test_a_failed_fetch_is_reported_in_the_note(monkeypatch):
    class _FailingTranscriber:
        def __init__(self, **_kwargs):
            raise custom_endpoint_provider.TranscriptionError("HTTP 401 refused")

    monkeypatch.setattr(
        custom_endpoint_provider, "CustomEndpointTranscriber", _FailingTranscriber
    )
    dialog, _store = _dialog()
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)
        _fetch_and_deliver(dialog)
        assert "Could not fetch models: HTTP 401 refused" in (
            dialog.remote_model_note_label.text()
        )
        assert dialog.fetch_models_button.isEnabled()
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("error", [RuntimeError, MemoryError])
def test_a_fetch_that_cannot_start_gives_the_button_back(monkeypatch, error):
    class _RefusingThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise error("can't start new thread")

    dialog, _store = _dialog()
    try:
        monkeypatch.setattr(threading, "Thread", _RefusingThread)
        _fetch_and_deliver(dialog)
        assert dialog._active_models_fetch_thread is None
        assert dialog._background_work_active() is False
        assert dialog.fetch_models_button.isEnabled()
        assert "Could not start the model fetch" in (
            dialog.remote_model_note_label.text()
        )
    finally:
        dialog.deleteLater()


def _listed_models(dialog: SettingsDialog) -> list[str]:
    combo = dialog.remote_model_combo
    return [combo.itemData(i) for i in range(combo.count())]


_ENDPOINT_A = "http://gateway-a.example/v1"
_ENDPOINT_B = "http://gateway-b.example/v1"


def _settings_with_a_list_from_a() -> AppSettings:
    """A list refreshed against endpoint A, saved together with A."""
    dialog, store = _dialog(
        AppSettings(
            engine="custom",
            custom_endpoint=_ENDPOINT_A,
            custom_model="a-model",
            custom_key_command="print-token",
        )
    )
    try:
        dialog._models_fetch_endpoint = _ENDPOINT_A
        dialog._on_models_fetched(dialog._models_fetch_id, True, ("a-model", "a-other"))
        dialog._save()
        assert store.saved is not None
        return store.saved
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("reply", [("a-model",), (), "A is unavailable"])
def test_a_delayed_refresh_does_not_change_the_new_endpoint(reply):
    dialog, _store = _dialog(
        AppSettings(
            engine="custom",
            custom_endpoint=_ENDPOINT_A,
            custom_key_command="print-token",
        )
    )
    try:
        dialog._models_fetch_endpoint = _ENDPOINT_A
        dialog._set_model_list_note("custom", "Fetching the endpoint's models...")
        dialog.custom_endpoint_edit.setText(_ENDPOINT_B)
        note = dialog.remote_model_note_label.text()
        assert "Fetching" not in note

        dialog._on_models_fetched(
            dialog._models_fetch_id, isinstance(reply, tuple), reply
        )

        assert _listed_models(dialog) == []
        assert dialog.remote_model_combo.currentText() == ""
        assert dialog.remote_model_note_label.text() == note
        if reply == ("a-model",):
            dialog.custom_endpoint_edit.setText(_ENDPOINT_A)
            assert "a-model" in _listed_models(dialog)
    finally:
        dialog.deleteLater()


def test_a_new_base_url_does_not_offer_the_old_endpoints_models():
    """The list describes the endpoint it was refreshed against. Changed to
    B and saved, the reopened dialog still offered A's models and said "2
    models listed at the last Refresh"."""
    stored = _settings_with_a_list_from_a()
    dialog, store = _dialog(stored)
    try:
        assert "a-other" in _listed_models(dialog)

        dialog.custom_endpoint_edit.setText(_ENDPOINT_B)
        dialog.custom_key_command_edit.clear()

        assert "a-other" not in _listed_models(dialog)
        dialog._save()
        assert store.saved is not None
    finally:
        dialog.deleteLater()
    reopened, _store = _dialog(store.saved)
    try:
        assert "a-other" not in _listed_models(reopened)
        assert "listed at the last Refresh" not in (
            reopened.remote_model_note_label.text()
        )
    finally:
        reopened.deleteLater()


def test_going_back_to_the_old_base_url_offers_its_list_again():
    stored = _settings_with_a_list_from_a()
    dialog, _store = _dialog(stored)
    try:
        dialog.custom_endpoint_edit.setText(_ENDPOINT_B)
        dialog.custom_endpoint_edit.setText(_ENDPOINT_A + "/")
        assert "a-other" in _listed_models(dialog)
    finally:
        dialog.deleteLater()


def test_a_base_url_saved_with_the_api_keys_does_not_inherit_the_old_list():
    """Save API Keys writes the URL but not the list; the list must not then
    pass for the new endpoint's."""
    stored = _settings_with_a_list_from_a()
    dialog, store = _dialog(stored)
    try:
        dialog.custom_endpoint_edit.setText(_ENDPOINT_B)
        dialog.custom_key_command_edit.clear()
        dialog._save_api_keys_only()
        assert store.saved is not None
        assert store.saved.custom_endpoint == _ENDPOINT_B
    finally:
        dialog.deleteLater()
    reopened, _store = _dialog(store.saved)
    try:
        assert "a-other" not in _listed_models(reopened)
    finally:
        reopened.deleteLater()


def test_a_refresh_that_lists_nothing_keeps_the_saved_list():
    """An endpoint that answered with no models (an outage, a key without
    rights) wiped the saved list on the next Save, without saying so."""
    stored = _settings_with_a_list_from_a()
    dialog, _store = _dialog(stored)
    try:
        dialog._models_fetch_endpoint = _ENDPOINT_A
        dialog._on_models_fetched(dialog._models_fetch_id, True, ())

        assert "a-other" in _listed_models(dialog)
        note = dialog.remote_model_note_label.text()
        assert "listed no models" in note and "kept" in note
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


# -- OpenRouter: the same editable model row and Refresh, its own list --------

_OPENROUTER = AppSettings(engine="openrouter", has_openrouter_key=True)


def _openrouter_dialog(
    settings: AppSettings = _OPENROUTER, secrets: dict[str, str] | None = None
):
    return _dialog(settings, secrets if secrets is not None else {"openrouter": "k"})


def _fake_openrouter(monkeypatch, seen: list[dict], ids=("b/model", "a/model")):
    from stt_app.transcriber import openrouter_provider

    class _FakeTranscriber:
        def __init__(self, **kwargs):
            seen.append(kwargs)

        def list_models(self):
            return [CustomEndpointModel(model_id) for model_id in ids]

    monkeypatch.setattr(openrouter_provider, "OpenRouterTranscriber", _FakeTranscriber)


def test_openrouter_shows_the_editable_model_row_with_its_default():
    dialog, _store = _openrouter_dialog()
    try:
        assert dialog.remote_model_combo.isEditable()
        assert dialog.remote_model_combo.currentText() == "openai/gpt-transcribe"
        assert not dialog.fetch_models_button.isHidden()
        assert "OpenRouter" in dialog.fetch_models_button.toolTip()
        assert "output_modalities=transcription" in dialog.fetch_models_button.toolTip()
        placeholder = dialog.remote_model_combo.lineEdit().placeholderText()
        assert "openai/gpt-transcribe" in placeholder
        # Its note is its own: it names OpenRouter and needs no base URL.
        assert "OpenRouter" in dialog.remote_model_note_label.text()
        assert "Providers tab" not in dialog.remote_model_note_label.text()
        assert dialog._provider_test_buttons["openrouter"].isEnabled()
    finally:
        dialog.deleteLater()


def test_a_refresh_of_openrouter_lists_the_models_without_the_custom_fields(
    monkeypatch,
):
    seen: list[dict] = []
    _fake_openrouter(monkeypatch, seen)
    dialog, store = _openrouter_dialog(secrets={})
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)

        _fetch_and_deliver(dialog)

        # Public list: built to list only, with whatever key is entered (none).
        assert seen == [{"api_key": "", "listing_only": True}]
        combo = dialog.remote_model_combo
        assert [combo.itemData(i) for i in range(combo.count())] == [
            "openai/gpt-transcribe",
            "b/model",
            "a/model",
        ]
        # Without a key the note under the row is the missing-key warning (it
        # takes precedence); the Refresh result is kept behind it.
        assert "No OpenRouter API key yet" in dialog.remote_model_note_label.text()
        assert (
            "OpenRouter offers 2 models, but not 'openai/gpt-transcribe'"
            in (dialog._model_list_notes["openrouter"][0])
        )
        assert dialog.fetch_models_button.isEnabled()
        assert dialog.has_unsaved_changes()

        dialog._save()

        assert store.saved is not None
        assert store.saved.openrouter_models == ("b/model", "a/model")
        assert store.saved.openrouter_model == "openai/gpt-transcribe"
        # The custom endpoint's own list is not touched.
        assert store.saved.custom_models == ()
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_the_saved_openrouter_list_is_offered_after_a_restart():
    dialog, store = _openrouter_dialog(
        AppSettings(
            engine="openrouter",
            has_openrouter_key=True,
            openrouter_model="b/model",
            openrouter_models=("b/model", "a/model"),
        )
    )
    try:
        combo = dialog.remote_model_combo
        assert [combo.itemData(i) for i in range(combo.count())] == [
            "b/model",
            "a/model",
        ]
        assert "2 models listed at the last Refresh" in (
            dialog.remote_model_note_label.text()
        )
        assert not dialog.has_unsaved_changes()
        dialog._save()
        assert store.saved is None, "an untouched Save rewrote the file"
    finally:
        dialog.deleteLater()


def test_a_typed_openrouter_model_is_saved_and_an_empty_one_is_the_default():
    dialog, store = _openrouter_dialog()
    try:
        dialog.remote_model_combo.lineEdit().textEdited.emit("google/chirp-3")
        assert dialog.has_unsaved_changes()
        dialog._save()
        assert store.saved is not None
        assert store.saved.openrouter_model == "google/chirp-3"
        assert store.saved.custom_model == ""

        dialog.remote_model_combo.lineEdit().textEdited.emit("   ")
        assert dialog._remote_model_value_for_provider("openrouter") == (
            "openai/gpt-transcribe"
        )
    finally:
        dialog.deleteLater()


def test_typing_a_retired_openrouter_model_names_the_successor_before_saving():
    dialog, store = _openrouter_dialog()
    try:
        dialog._model_list_notes["openrouter"] = ("Refresh failed", True)
        edit = dialog.remote_model_combo.lineEdit()
        edit.textEdited.emit("microsoft/mai-transcribe-2")
        note = dialog.remote_model_note_label.text()
        assert note.startswith("Audio is sent to OpenRouter")
        assert "replaced by microsoft/mai-transcribe-2.5" in note
        assert "Refresh failed" in note
        assert dialog.remote_model_note_label.toolTip() == f"{note}\nRefresh failed"
        assert dialog.fetch_models_button.accessibleDescription() == "Refresh failed"
        assert "Refresh failed" in dialog.fetch_models_button.whatsThis()
        edit.textEdited.emit("my/other-model")
        assert dialog.remote_model_note_label.text() == "Refresh failed"
        assert dialog.remote_model_note_label.toolTip() == "Refresh failed"
        assert not dialog.fetch_models_button.accessibleDescription()
        assert not dialog.fetch_models_button.whatsThis()
        edit.textEdited.emit("microsoft/mai-transcribe-2")
        dialog._save()
        assert store.saved is not None
        assert store.saved.openrouter_model == "microsoft/mai-transcribe-2.5"
    finally:
        dialog.deleteLater()


def test_the_two_listed_engines_keep_their_own_lists_and_notes(monkeypatch):
    """A Refresh of one engine paints neither its list nor its note under the
    other's picker."""
    seen: list[dict] = []
    _fake_openrouter(monkeypatch, seen)
    dialog, _store = _dialog(
        AppSettings(
            engine="openrouter",
            custom_endpoint="http://x/v1",
            custom_model="whisper-1",
            custom_models=("custom-only",),
            custom_models_endpoint="http://x/v1",
            custom_key_command="print-token",
        ),
        secrets={"openrouter": "k"},
    )
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)
        _fetch_and_deliver(dialog)
        assert dialog._openrouter_fetched_models == ("b/model", "a/model")
        assert dialog._custom_fetched_models == ("custom-only",)

        dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("custom"))
        combo = dialog.remote_model_combo
        assert [combo.itemData(i) for i in range(combo.count())] == [
            "whisper-1",
            "custom-only",
        ]
        assert "OpenRouter" not in dialog.remote_model_note_label.text()
        assert dialog.fetch_models_button.toolTip().startswith(
            "Ask the custom endpoint"
        )
    finally:
        dialog.deleteLater()


def test_a_refresh_that_lists_nothing_keeps_openrouters_saved_list():
    dialog, _store = _openrouter_dialog(
        AppSettings(
            engine="openrouter",
            has_openrouter_key=True,
            openrouter_models=("a/model",),
        )
    )
    try:
        dialog._models_fetch_engine = "openrouter"
        dialog._on_models_fetched(dialog._models_fetch_id, True, ())

        assert dialog._openrouter_fetched_models == ("a/model",)
        note = dialog.remote_model_note_label.text()
        assert "OpenRouter listed no models" in note and "kept" in note
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_a_failed_refresh_of_openrouter_says_why(monkeypatch):
    from stt_app.transcriber import openrouter_provider

    class _Failing:
        def __init__(self, **_kwargs):
            pass

        def list_models(self):
            raise RuntimeError("network down")

    monkeypatch.setattr(openrouter_provider, "OpenRouterTranscriber", _Failing)
    dialog, _store = _openrouter_dialog()
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)
        _fetch_and_deliver(dialog)
        assert "Could not fetch models: network down" in (
            dialog.remote_model_note_label.text()
        )
        assert dialog.fetch_models_button.isEnabled()
    finally:
        dialog.deleteLater()
