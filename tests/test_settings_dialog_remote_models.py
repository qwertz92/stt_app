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
    RETIRED_REMOTE_MODELS,
)
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_dialog_helpers import (
    LISTED_MODEL_SUFFIX,
    UNTESTED_MODEL_SUFFIX,
    model_choices_for_engine,
)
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


def _fetch_and_deliver(dialog: SettingsDialog) -> None:
    dialog._fetch_models()
    # The worker reports through a `GuiThreadReporter`, queued to the GUI
    # thread even when it ran inline.
    QtWidgets.QApplication.processEvents()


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
        _type(dialog, "  MAI-Transcribe-3 ")
        dialog._save()
        assert store.saved is not None
        assert store.saved.azure_speech_model == "MAI-Transcribe-3"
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
        _fetch_and_deliver(dialog)

        assert calls == [("groq", "groq-key", "")]
        assert dialog.remote_model_combo.currentData() == DEFAULT_GROQ_MODEL
        assert (
            "whisper-large-v4",
            f"whisper-large-v4 ({LISTED_MODEL_SUFFIX})",
        ) in _items(dialog)
        assert "Groq lists 2 speech models; 1 this app version" in _note(dialog)
        assert "new" not in _note(dialog)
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
        _fetch_and_deliver(dialog)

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
        _fetch_and_deliver(dialog)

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
        _fetch_and_deliver(dialog)
        assert calls == [("soniox", "eu")]
        assert "none beyond this app version's models" in _note(dialog)
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize(
    ("engine", "change"),
    [
        *[
            (engine, "key")
            for engine in (*REMOTE_MODEL_LIST_ENGINES, "openrouter", "custom")
        ],
        ("deepgram", "region"),
        ("soniox", "region"),
    ],
)
def test_refresh_discards_an_old_request_and_clears_the_old_list(
    monkeypatch, engine, change
):
    class PausedThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    custom_url = "https://gateway.example/v1"
    dialog, _, _ = _dialog(
        AppSettings(
            engine=engine,
            custom_endpoint=custom_url,
            custom_models_endpoint=custom_url,
            custom_models=("old-listed-id",),
            openrouter_models=("old-listed-id",),
            discovered_models={engine: ("old-listed-id",)},
        ),
        secrets={engine: "synthetic-old-key"},
    )
    try:
        monkeypatch.setattr(threading, "Thread", PausedThread)
        assert dialog._fetched_models_for(engine) == ("old-listed-id",)
        dialog._fetch_models()
        fetch_id = dialog._models_fetch_id

        if change == "key":
            dialog._provider_key_edits[engine].setText("synthetic-new-key")
        else:
            region = dialog._provider_region_combos[engine]
            region.setCurrentIndex(region.findData("eu"))

        cached_after_change = dialog._fetched_models_for(engine)
        dialog._on_models_fetched(fetch_id, True, ("late-listed-id",))

        assert not dialog._fetched_models_for(engine)
        assert not cached_after_change
        assert dialog.fetch_models_button.isEnabled()
        assert "Fetching" not in _note(dialog)
        assert "Could not" not in _note(dialog)
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_saving_a_region_and_replacement_key_removes_the_previous_lists(
    no_listing, save_method
):
    dialog, store, _ = _dialog(
        AppSettings(
            engine="soniox",
            discovered_models={
                "soniox": ("old-soniox-id",),
                "groq": ("old-groq-id",),
                "openai": ("keep-openai-id",),
            },
        )
    )
    try:
        region = dialog._provider_region_combos["soniox"]
        region.setCurrentIndex(region.findData("eu"))
        dialog.groq_key_edit.setText("synthetic-replacement-key")

        getattr(dialog, save_method)()

        assert store.saved.soniox_region == "eu"
        assert store.saved.discovered_models == {"openai": ("keep-openai-id",)}
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_key_only_save_leaves_a_list_for_the_replacement_key_ready_for_main_save(
    monkeypatch,
):
    dialog, store, _ = _dialog(
        AppSettings(engine="groq", discovered_models={"groq": ("old-groq-id",)})
    )
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)
        monkeypatch.setattr(
            model_listing,
            "list_engine_models",
            lambda engine, api_key, region: ("whisper-new-id",),
        )
        dialog.groq_key_edit.setText("synthetic-replacement-key")
        _fetch_and_deliver(dialog)
        dialog._save_api_keys_only()

        assert store.saved.discovered_models == {}
        assert dialog._fetched_models_for("groq") == ("whisper-new-id",)
        assert dialog.has_unsaved_changes()

        dialog._save()
        assert store.saved.discovered_models == {"groq": ("whisper-new-id",)}
        assert not dialog.has_unsaved_changes()
    finally:
        dialog.deleteLater()


def test_key_only_retry_clears_the_old_list_even_after_a_reload(
    monkeypatch, no_listing
):
    dialog, store, secrets = _dialog(
        AppSettings(
            engine="groq",
            has_groq_key=True,
            discovered_models={"groq": ("old-groq-id",), "openai": ("keep-openai-id",)},
        )
    )
    try:
        dialog.groq_key_edit.setText("synthetic-replacement-key")

        with monkeypatch.context() as patch:
            patch.setattr(store, "save", _refuse_settings_write)
            dialog._save_api_keys_only()

        assert secrets.get_api_key("groq") == "synthetic-replacement-key"
        assert store.load().discovered_models["groq"] == ("old-groq-id",)
        dialog.reload_from_store()
        shown_after_reload = dialog._fetched_models_for("groq")
        dialog._save_api_keys_only()

        assert store.load().discovered_models == {"openai": ("keep-openai-id",)}
        assert not shown_after_reload
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("routing_field", ["custom_key_command", "custom_endpoint"])
@pytest.mark.parametrize("failed_key_save", [False, True])
def test_refresh_does_not_replace_a_list_for_a_concurrently_saved_custom_route(
    monkeypatch, tmp_path, routing_field, failed_key_save
):
    from stt_app.settings_store import SettingsStore
    from stt_app.transcriber.custom_endpoint_provider import (
        CustomEndpointModel,
        CustomEndpointTranscriber,
    )

    url_a = "https://gateway-a.example/v1"
    url_b = (
        "https://gateway-b.example/v1" if routing_field == "custom_endpoint" else url_a
    )
    old = AppSettings(
        engine="custom",
        custom_endpoint=url_a,
        custom_key_command="command-a",
        custom_models_endpoint=url_a,
        custom_models=("list-a",),
        has_custom_key=True,
    )
    store = SettingsStore(tmp_path / "settings.json")
    store.save(old)
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore({"custom": "synthetic-old-key"}),
        app_logger=_FakeLogger(),
    )
    try:
        monkeypatch.setattr(threading, "Thread", _ImmediateThread)
        monkeypatch.setattr(
            CustomEndpointTranscriber,
            "list_models",
            lambda _self: [CustomEndpointModel("new-list-a", "")],
        )
        if failed_key_save:
            dialog.custom_key_edit.setText("synthetic-new-key")
            with monkeypatch.context() as patch:
                patch.setattr(store, "save", _refuse_settings_write)
                dialog._save_api_keys_only()

        other = SettingsStore(store.path)
        changed = url_b if routing_field == "custom_endpoint" else "command-b"
        other.update_fields(
            **{routing_field: changed},
            custom_models=("list-b",),
            custom_models_endpoint=url_b,
        )
        _fetch_and_deliver(dialog)
        assert dialog._fetched_models_for("custom") == ("new-list-a",)

        dialog._save()

        saved = other.load()
        assert getattr(saved, routing_field) == changed
        assert saved.custom_models_endpoint == url_b
        assert saved.custom_models == ("list-b",)
    finally:
        dialog.deleteLater()


def _refuse_settings_write(_settings):
    raise OSError("settings file is temporarily locked")


@pytest.mark.parametrize("save_method", ["_save", "_save_api_keys_only"])
def test_a_concurrent_route_edit_requires_reentry_before_the_old_list_is_dropped(
    tmp_path, save_method
):
    from stt_app.settings_store import SettingsStore

    url_a = "https://gateway-a.example/v1"
    url_b = "https://gateway-b.example/v1"
    store = SettingsStore(tmp_path / "settings.json")
    store.save(
        AppSettings(
            engine="custom", custom_endpoint=url_a, custom_key_command="command-a"
        )
    )
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_FakeSecretStore(),
        app_logger=_FakeLogger(),
    )
    try:
        SettingsStore(store.path).update_fields(
            custom_endpoint=url_b,
            custom_models_endpoint=url_b,
            custom_models=("list-b",),
        )
        dialog.custom_key_command_edit.setText("command-c")

        getattr(dialog, save_method)()

        saved = store.load()
        assert saved.custom_endpoint == url_b
        assert saved.custom_key_command == "command-a"
        assert saved.custom_models == ("list-b",)

        dialog.custom_endpoint_edit.setText(url_b)
        dialog.custom_key_command_edit.clear()
        dialog.custom_key_command_edit.setText("command-c")
        getattr(dialog, save_method)()

        saved = store.load()
        assert saved.custom_endpoint == url_b
        assert saved.custom_key_command == "command-c"
        assert not saved.custom_models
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
        if engine == "gemini":
            # Google lists its models; none of them is marked as transcribing.
            assert "Google's list marks no speech models" in _note(dialog)
            assert "publishes no model list" not in _note(dialog)
            assert "a new id can be typed" in _note(dialog)
        else:
            assert "publishes no model list; a new model id can be typed" in (
                _note(dialog)
            )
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
            typed = [(f"{DEFAULT_REMOTE_MODELS[engine]}-next", "not tested")]
            retired = sorted(RETIRED_REMOTE_MODELS.get(engine, {}), key=len)
            if retired:
                typed.append((retired[-1], "was retired"))
            for text, expected in typed:
                _type(dialog, text)
                app.processEvents()
                label = dialog.remote_model_note_label
                assert expected in label.text(), engine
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


# --- Review of 2026-12-08 ---------------------------------------------------


@pytest.mark.parametrize(
    ("engine", "typed", "successor", "field"),
    [
        ("openai", "whisper-1", "gpt-transcribe", "openai_model"),
        ("assemblyai", "best", "assemblyai-stt-3-7", "assemblyai_model"),
        ("assemblyai", "nano", "assemblyai-stt-3-7", "assemblyai_model"),
        ("elevenlabs", "scribe_v1", "scribe_v3", "elevenlabs_model"),
    ],
)
def test_a_typed_retired_id_names_the_model_save_will_use(
    no_listing, engine, typed, successor, field
):
    dialog, store, _secrets = _dialog(AppSettings(engine=engine, mode="batch"))
    try:
        _type(dialog, typed)

        assert f"'{typed}' was retired;" in _note(dialog)
        assert "will be used instead" in _note(dialog)
        dialog._save()
        assert store.saved is not None
        assert getattr(store.saved, field) == successor
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize(
    ("engine", "listed", "offered"),
    [
        (
            "openai",
            (
                "gpt-transcribe",
                "GPT-Transcribe",
                "gpt-4o-transcribe-diarize",
                "gpt-4o-mini-transcribe-2025-03-20",
                "gpt-transcribe-2025-12-01",
                "whisper-1",
                "gpt-transcribe-2",
            ),
            ("gpt-transcribe-2",),
        ),
        (
            "deepgram",
            ("nova-2-general", "enhanced-general", "base", "whisper-large", "nova-4"),
            ("nova-4",),
        ),
        (
            "mistral",
            (
                "voxtral-mini-latest",
                "voxtral-mini-2507",
                "voxtral-small-2507",
                "voxtral-mini-2602",
                "voxtral-mini-transcribe-3-0-2602",
                "voxtral-mini-transcribe-4",
            ),
            ("voxtral-mini-transcribe-4",),
        ),
        (
            "groq",
            ("distil-whisper-large-v3-en", "whisper-large-v4"),
            ("whisper-large-v4",),
        ),
        ("soniox", ("stt-async-preview", "stt-async-v7"), ("stt-async-v7",)),
    ],
)
def test_refresh_offers_no_known_snapshot_alias_or_older_family(
    engine, listed, offered
):
    roster = [value for value, _label in model_choices_for_engine(engine)]

    choices = model_choices_for_engine(engine, (), listed)

    extra = choices[len(roster) :]
    assert [value for value, _label in extra] == list(offered)
    for value, label in extra:
        assert label == f"{value} ({LISTED_MODEL_SUFFIX})"
        assert "new" not in label


def test_an_id_differing_from_a_known_one_only_in_case_is_not_offered_twice():
    roster = model_choices_for_engine("openai")

    assert model_choices_for_engine(
        "openai", ("GPT-Transcribe", " gpt-transcribe ")
    ) == (roster)
    choices = model_choices_for_engine(
        "openai", ("Gpt-Transcribe-2",), ("gpt-transcribe-2",)
    )
    # The saved pick keeps the label of the list it came from.
    assert choices[len(roster) :] == (
        ("Gpt-Transcribe-2", f"Gpt-Transcribe-2 ({LISTED_MODEL_SUFFIX})"),
    )
    assert model_choices_for_engine("openai", ("gpt-transcribe-2",))[len(roster) :] == (
        ("gpt-transcribe-2", f"gpt-transcribe-2 ({UNTESTED_MODEL_SUFFIX})"),
    )


def test_a_saved_pick_from_the_vendor_list_keeps_its_label_after_a_reopen(
    no_listing,
):
    dialog, _store, _secrets = _dialog(
        AppSettings(
            engine="groq",
            groq_model="whisper-large-v4",
            discovered_models={"groq": ("whisper-large-v4",)},
        )
    )
    try:
        assert dialog.remote_model_combo.currentData() == "whisper-large-v4"
        assert (
            "whisper-large-v4",
            f"whisper-large-v4 ({LISTED_MODEL_SUFFIX})",
        ) in _items(dialog)
    finally:
        dialog.deleteLater()


def test_the_retired_note_quotes_a_short_clean_id(no_listing):
    dialog, _store, _secrets = _dialog(AppSettings(engine="assemblyai", mode="batch"))
    try:
        _type(dialog, "BEST")
        assert _note(dialog) == (
            "'BEST' was retired; assemblyai-stt-3-7 will be used instead."
        )
    finally:
        dialog.deleteLater()


def test_a_save_keeps_a_list_another_instance_saved_for_another_engine(
    monkeypatch, tmp_path
):
    from dataclasses import replace

    from stt_app.settings_store import SettingsStore

    path = tmp_path / "settings.json"
    SettingsStore(path).save(AppSettings(engine="groq"))
    monkeypatch.setattr(
        model_listing,
        "list_engine_models",
        lambda engine, api_key, *, region="": ("whisper-large-v4",),
    )
    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = SettingsDialog(
        settings_store=SettingsStore(path),
        secret_store=_FakeSecretStore(_KEYS),
        app_logger=_FakeLogger(),
    )
    try:
        _fetch_and_deliver(dialog)
        # Another instance refreshes Deepgram and saves meanwhile.
        other = SettingsStore(path)
        other.save(replace(other.load(), discovered_models={"deepgram": ("nova-4",)}))

        dialog._save()

        assert SettingsStore(path).load().discovered_models == {
            "deepgram": ("nova-4",),
            "groq": ("whisper-large-v4",),
        }
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize("engine", [*REMOTE_MODEL_LIST_ENGINES, "custom", "openrouter"])
def test_the_refresh_worker_is_handed_no_widget(monkeypatch, engine, no_listing):
    started: list[tuple] = []

    class _RecordingThread:
        def __init__(self, *, target, args=(), **_kwargs):
            started.append((target, args))

        def start(self):
            pass

    dialog, _store, _secrets = _dialog(
        AppSettings(engine=engine, custom_endpoint="https://gateway.example/v1")
    )
    try:
        monkeypatch.setattr(threading, "Thread", _RecordingThread)
        dialog._fetch_models()

        [(target, args)] = started
        assert getattr(target, "__self__", None) is None
        assert not any(isinstance(arg, QtCore.QObject) for arg in args)
    finally:
        dialog.deleteLater()
