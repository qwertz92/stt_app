import dataclasses
import json
import logging
import math

import pytest

from stt_app import persistence
from stt_app.config import (
    DEFAULT_ALLOW_INSECURE_KEY_STORAGE,
    DEFAULT_ASSEMBLYAI_MODEL,
    DEFAULT_CANCEL_HOTKEY,
    DEFAULT_DEEPGRAM_MODEL,
    DEFAULT_DISPLAY_TIMEZONE,
    DEFAULT_ELEVENLABS_MODEL,
    DEFAULT_ENGINE,
    DEFAULT_HISTORY_MAX_ITEMS,
    DEFAULT_HOTKEY,
    DEFAULT_KEEP_ONNX_MODEL_LOADED,
    DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD,
    DEFAULT_LANGUAGE_MODE,
    DEFAULT_MODE,
    DEFAULT_MODEL_SIZE,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_OVERLAY_ALWAYS_ON_TOP,
    DEFAULT_OVERLAY_CORNER,
    DEFAULT_OVERLAY_OPACITY_PERCENT,
    DEFAULT_PASTE_MODE,
    DEFAULT_RECORDINGS_MAX_COUNT,
    DEFAULT_SAVE_LAST_WAV,
    DEFAULT_SHOW_OVERLAY_HOTKEY,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    DEFAULT_START_BEEP_TONE,
    DEFAULT_VAD_ENERGY_THRESHOLD,
    NEVER_DOWNLOAD_LABEL,
    RECORDINGS_MAX_COUNT_CEILING,
    RECORDINGS_MAX_COUNT_UNLIMITED,
    RETIRED_LOCAL_MODEL_SUCCESSORS,
    VALID_MODEL_SIZES,
    parse_custom_vocabulary,
)
from stt_app.persistence import StoreUnavailableError, backup_path
from stt_app.settings_dialog_helpers import (
    local_model_short_label,
    model_move_notices,
)
from stt_app.settings_store import (
    CURRENT_SCHEMA_VERSION,
    AppSettings,
    SettingsStore,
)
from stt_app.transcript_history import TranscriptHistoryEntry, TranscriptHistoryStore


@pytest.mark.parametrize("failure", ["backup read", "backup unlink", "primary replace"])
def test_storage_opt_out_preserves_settings_if_commit_is_refused(
    tmp_path, monkeypatch, failure
):
    path = tmp_path / "settings.json"
    backup = backup_path(path)
    store = SettingsStore(path)
    old = AppSettings(allow_insecure_key_storage=True, history_max_items=0)
    store.save(old, extra={"future_setting": "keep"})
    primary_bytes = path.read_bytes()
    backup_bytes = backup.read_bytes()
    path_type = type(path)
    read_bytes = path_type.read_bytes
    unlink = path_type.unlink
    replace = path_type.replace

    def read_or_refuse(file):
        if file == backup and failure == "backup read":
            raise PermissionError("backup read refused")
        return read_bytes(file)

    def unlink_or_refuse(file, *args, **kwargs):
        if file == backup and failure == "backup unlink":
            raise PermissionError("backup unlink refused")
        return unlink(file, *args, **kwargs)

    def replace_or_refuse(file, target):
        if target == path and failure == "primary replace":
            raise PermissionError("primary replace refused")
        return replace(file, target)

    with monkeypatch.context() as fault:
        fault.setattr(path_type, "read_bytes", read_or_refuse)
        fault.setattr(path_type, "unlink", unlink_or_refuse)
        fault.setattr(path_type, "replace", replace_or_refuse)
        with pytest.raises(PermissionError, match="refused"):
            store.update_fields(allow_insecure_key_storage=False)

    assert path.read_bytes() == primary_bytes
    assert backup.read_bytes() == backup_bytes
    store.update_fields(allow_insecure_key_storage=False)
    path.unlink()
    assert store.load().history_max_items == 0
    assert not store.load().allow_insecure_key_storage
    assert json.loads(path.read_bytes())["future_setting"] == "keep"


def test_storage_opt_out_preserves_only_copy_when_primary_cannot_be_recovered(
    tmp_path, monkeypatch
):
    path = tmp_path / "settings.json"
    backup = backup_path(path)
    store = SettingsStore(path)
    store.save(AppSettings(allow_insecure_key_storage=True, history_max_items=0))
    backup_bytes = backup.read_bytes()
    path.unlink()
    write = persistence.atomic_write_text

    def refuse_primary(file, *args, **kwargs):
        if file == path:
            raise PermissionError("primary recovery refused")
        return write(file, *args, **kwargs)

    monkeypatch.setattr(persistence, "atomic_write_text", refuse_primary)
    with pytest.raises(StoreUnavailableError):
        store.update_fields(allow_insecure_key_storage=False)

    assert not path.exists()
    assert backup.read_bytes() == backup_bytes


def test_an_empty_settings_object_does_not_reset_unlimited_history(tmp_path):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.save(AppSettings(history_max_items=0, language_mode="de"))
    path.write_text("{}", encoding="utf-8")

    restored = store.load_for_edit()
    assert restored.history_max_items == 0
    assert restored.language_mode == "de"
    for candidate in (path, backup_path(path)):
        assert (
            json.loads(candidate.read_text(encoding="utf-8"))["history_max_items"] == 0
        )


@pytest.mark.parametrize(
    ("backed_up_limit", "backup_schema", "expected"),
    [
        (0, CURRENT_SCHEMA_VERSION, 0),
        (800, CURRENT_SCHEMA_VERSION, 800),
        (20, CURRENT_SCHEMA_VERSION, 20),
        (20, 15, DEFAULT_HISTORY_MAX_ITEMS),
    ],
)
def test_a_malformed_history_limit_recovers_only_that_field(
    tmp_path, backed_up_limit, backup_schema, expected
):
    path = tmp_path / "settings.json"
    primary = AppSettings(language_mode="de", overlay_opacity_percent=40).to_dict()
    primary["history_max_items"] = None
    path.write_text(json.dumps(primary), encoding="utf-8")
    backup = backup_path(path)
    backup.write_text(
        json.dumps(
            {"schema_version": backup_schema, "history_max_items": backed_up_limit}
        ),
        encoding="utf-8",
    )

    restored = SettingsStore(path).load_for_edit()

    assert restored.history_max_items == expected
    for candidate in (path, backup):
        saved = json.loads(candidate.read_text(encoding="utf-8"))
        assert saved["history_max_items"] == expected
        assert saved["language_mode"] == "de"
        assert saved["overlay_opacity_percent"] == 40


@pytest.mark.parametrize(
    ("primary_retention", "expected"),
    [({}, DEFAULT_HISTORY_MAX_ITEMS), ({"history_max_items": 20}, 20)],
)
def test_valid_or_missing_history_limit_uses_the_primary(
    tmp_path, primary_retention, expected
):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.save(AppSettings(history_max_items=0))
    primary = {"schema_version": CURRENT_SCHEMA_VERSION, **primary_retention}
    path.write_text(json.dumps(primary), encoding="utf-8")

    assert store.load_for_edit().history_max_items == expected


@pytest.mark.parametrize(
    ("primary", "entry_count", "expected_limit"),
    [
        ("malformed limit", 19, 20),
        ("malformed limit", 20, 0),
        ("malformed limit", 21, 0),
        ("missing limit", DEFAULT_HISTORY_MAX_ITEMS, 0),
        ("missing file", 21, 0),
    ],
)
def test_recovering_history_retention_keeps_existing_entries_on_next_append(
    tmp_path, primary, entry_count, expected_limit
):
    path = tmp_path / "settings.json"
    settings_store = SettingsStore(path)
    settings_store.save(AppSettings(history_max_items=20))
    if primary == "missing file":
        path.unlink()
    elif primary == "missing limit":
        path.write_text('{"language_mode": "de"}', encoding="utf-8")
    else:
        path.write_text('{"history_max_items": null}', encoding="utf-8")

    history = TranscriptHistoryStore(path=tmp_path / "transcript_history.json")
    entries = [
        TranscriptHistoryEntry.from_dict({"text": f"Existing transcript {index}"})
        for index in range(entry_count)
    ]
    history.save(entries)
    new_entry = TranscriptHistoryEntry.from_dict({"text": "Finished transcript"})

    assert history.add_entry(
        new_entry, lambda: settings_store.load_for_edit().history_max_items
    )

    assert history.load() == [*entries, new_entry]
    assert settings_store.load_for_edit().history_max_items == expected_limit


def test_recovering_a_backup_history_limit_waits_for_a_readable_count(
    tmp_path, files_no_read_gets_past
):
    path = tmp_path / "settings.json"
    backup = backup_path(path)
    history = tmp_path / "transcript_history.json"
    store = SettingsStore(path)
    store.save(AppSettings(history_max_items=20))
    primary_bytes = b'{"history_max_items": null, "language_mode": "de"}'
    path.write_bytes(primary_bytes)
    backup_bytes = backup.read_bytes()
    history_payload = json.dumps([{"text": "An entry"}] * 19)
    history.write_text(history_payload, encoding="utf-8")
    # The readable backup cannot tell us how many entries the primary holds.
    backup_path(history).write_text("[]", encoding="utf-8")

    with files_no_read_gets_past(history):
        startup = store.load()
        assert startup.language_mode == "de"
        assert startup.history_max_items == 0
        with pytest.raises(StoreUnavailableError, match=r"transcript_history\.json"):
            store.load_for_edit()

    assert path.read_bytes() == primary_bytes
    assert backup.read_bytes() == backup_bytes
    assert history.read_text(encoding="utf-8") == history_payload
    assert store.load_for_edit().history_max_items == 20


@pytest.mark.parametrize("damaged", ["primary", "backup"])
def test_settings_recover_after_excessive_json_nesting(tmp_path, damaged):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.save(AppSettings(history_max_items=0))
    nested = "[" * 10000 + "0" + "]" * 10000
    if damaged == "primary":
        path.write_text(nested, encoding="utf-8")
        expected = 0
    else:
        path.write_text('{"history_max_items": null}', encoding="utf-8")
        backup_path(path).write_text(nested, encoding="utf-8")
        expected = DEFAULT_HISTORY_MAX_ITEMS

    assert store.load_for_edit().history_max_items == expected


def test_startup_keeps_a_temporarily_unreadable_history_limit_backup(
    tmp_path, files_no_read_gets_past
):
    path = tmp_path / "settings.json"
    backup = backup_path(path)
    store = SettingsStore(path)
    store.save(AppSettings(history_max_items=0))
    primary_bytes = b'{"history_max_items": null, "language_mode": "de"}'
    path.write_bytes(primary_bytes)
    backup_bytes = backup.read_bytes()

    with files_no_read_gets_past(backup):
        assert store.load().language_mode == "de"
        with pytest.raises(StoreUnavailableError):
            store.load_for_edit()

    assert path.read_bytes() == primary_bytes
    assert backup.read_bytes() == backup_bytes
    assert store.load_for_edit().history_max_items == 0


@pytest.mark.parametrize(
    ("payload", "entry_count"),
    [
        (None, DEFAULT_HISTORY_MAX_ITEMS - 1),
        (
            {"history_max_items": DEFAULT_HISTORY_MAX_ITEMS},
            DEFAULT_HISTORY_MAX_ITEMS + 1,
        ),
        (
            {"schema_version": 15, "history_max_items": 20},
            DEFAULT_HISTORY_MAX_ITEMS + 1,
        ),
    ],
)
def test_history_reset_preserves_a_valid_limit_or_a_default_with_room(
    tmp_path, payload, entry_count
):
    path = tmp_path / "settings.json"
    history_path = tmp_path / "transcript_history.json"
    history_path.write_text(
        json.dumps([{"text": "An entry"}] * entry_count), encoding="utf-8"
    )
    if payload is not None:
        path.write_text(json.dumps(payload), encoding="utf-8")

    assert (
        SettingsStore(path).load_for_edit().history_max_items
        == DEFAULT_HISTORY_MAX_ITEMS
    )


def test_unreadable_history_during_settings_reset_is_kept_when_reads_resume(
    tmp_path, files_no_read_gets_past
):
    path = tmp_path / "settings.json"
    history_path = tmp_path / "transcript_history.json"
    history_payload = json.dumps([{"text": "An entry"}] * DEFAULT_HISTORY_MAX_ITEMS)
    history_path.write_text(history_payload, encoding="utf-8")
    # An older, smaller backup gives no information about the newer primary.
    backup_path(history_path).write_text("[]", encoding="utf-8")

    with files_no_read_gets_past(history_path):
        assert SettingsStore(path).load().history_max_items == 0

    assert history_path.read_text(encoding="utf-8") == history_payload
    assert backup_path(history_path).read_text(encoding="utf-8") == "[]"
    assert SettingsStore(path).load_for_edit().history_max_items == 0


def test_load_defaults_creates_file(tmp_path):
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)

    settings = store.load()

    assert settings.schema_version == CURRENT_SCHEMA_VERSION
    assert settings.hotkey == DEFAULT_HOTKEY
    assert settings.cancel_hotkey == DEFAULT_CANCEL_HOTKEY
    assert settings.show_overlay_hotkey == DEFAULT_SHOW_OVERLAY_HOTKEY
    assert settings.repaste_hotkey == ""
    assert settings.completion_beep_enabled is False
    assert settings.completion_beep_tone == "chime"
    assert settings.tray_middle_click_toggle is True
    assert settings.model_size == DEFAULT_MODEL_SIZE
    assert settings.language_mode == DEFAULT_LANGUAGE_MODE
    assert settings.vad_enabled is False
    assert settings.model_speech_detection_enabled is False
    assert settings.vad_energy_threshold == DEFAULT_VAD_ENERGY_THRESHOLD
    assert settings.save_last_wav is False
    assert settings.save_all_recordings is False
    assert settings.recordings_max_count == DEFAULT_RECORDINGS_MAX_COUNT
    assert settings.history_max_items == DEFAULT_HISTORY_MAX_ITEMS
    assert settings.display_timezone == DEFAULT_DISPLAY_TIMEZONE
    assert settings.overlay_opacity_percent == DEFAULT_OVERLAY_OPACITY_PERCENT
    assert settings.overlay_always_on_top == DEFAULT_OVERLAY_ALWAYS_ON_TOP
    assert settings.start_beep_enabled is False
    assert settings.start_beep_tone == DEFAULT_START_BEEP_TONE
    assert settings.overlay_corner == DEFAULT_OVERLAY_CORNER
    assert settings.engine == DEFAULT_ENGINE
    assert settings.mode == DEFAULT_MODE
    assert settings.concurrent_transcription_mode == "insert"
    assert settings.paste_mode == DEFAULT_PASTE_MODE
    assert settings.keep_transcript_in_clipboard == DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD
    assert settings.keep_onnx_model_loaded == DEFAULT_KEEP_ONNX_MODEL_LOADED
    assert settings.has_openai_key is False
    assert settings.has_deepgram_key is False
    assert settings.has_elevenlabs_key is False
    assert settings.openai_model == DEFAULT_OPENAI_MODEL
    assert settings.deepgram_model == DEFAULT_DEEPGRAM_MODEL
    assert settings.assemblyai_model == DEFAULT_ASSEMBLYAI_MODEL
    assert settings.elevenlabs_model == DEFAULT_ELEVENLABS_MODEL
    assert settings_path.exists()

    raw = json.loads(settings_path.read_text(encoding="utf-8"))
    assert raw["model_speech_detection_enabled"] is False
    assert raw["schema_version"] == CURRENT_SCHEMA_VERSION
    assert "openai_api_key" not in raw
    assert "deepgram_api_key" not in raw


def test_concurrent_transcription_mode_round_trips(tmp_path):
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)

    for mode in ("insert", "history", "cancel"):
        store.save(AppSettings(concurrent_transcription_mode=mode))
        assert store.load().concurrent_transcription_mode == mode


def test_display_timezone_round_trips_and_invalid_falls_back(tmp_path):
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)

    store.save(AppSettings(display_timezone="utc"))
    assert store.load().display_timezone == "utc"

    settings_path.write_text(json.dumps({"display_timezone": "mars"}), encoding="utf-8")
    assert store.load().display_timezone == DEFAULT_DISPLAY_TIMEZONE


def test_invalid_concurrent_transcription_mode_falls_back_to_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"concurrent_transcription_mode": "bogus"}), encoding="utf-8"
    )

    settings = SettingsStore(settings_path).load()

    assert settings.concurrent_transcription_mode == "insert"


def test_legacy_queue_boolean_migrates_to_mode(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"transcription_queue_enabled": False}), encoding="utf-8"
    )
    assert SettingsStore(settings_path).load().concurrent_transcription_mode == "cancel"

    settings_path.write_text(
        json.dumps({"transcription_queue_enabled": True}), encoding="utf-8"
    )
    assert SettingsStore(settings_path).load().concurrent_transcription_mode == "insert"


def test_load_fills_missing_values_with_defaults(tmp_path):
    settings_path = tmp_path / "settings.json"
    legacy = {
        "hotkey": "Ctrl+Shift+D",
        "model_size": "large-v3",
        "language_mode": "de",
        "vad_enabled": False,
    }
    settings_path.write_text(json.dumps(legacy), encoding="utf-8")

    store = SettingsStore(settings_path)
    settings = store.load()

    assert settings.schema_version == CURRENT_SCHEMA_VERSION
    assert settings.hotkey == "Ctrl+Shift+D"
    assert settings.model_size == "large-v3"
    assert settings.language_mode == "de"
    assert settings.vad_enabled is False
    assert settings.mode == DEFAULT_MODE
    assert settings.engine == DEFAULT_ENGINE
    assert settings.cancel_hotkey == DEFAULT_CANCEL_HOTKEY

    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == CURRENT_SCHEMA_VERSION
    assert persisted["mode"] == DEFAULT_MODE
    assert persisted["engine"] == DEFAULT_ENGINE


def test_legacy_default_history_limit_migrates_to_current_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"schema_version": 15, "history_max_items": 20}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.history_max_items == DEFAULT_HISTORY_MAX_ITEMS

    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == CURRENT_SCHEMA_VERSION
    assert persisted["history_max_items"] == DEFAULT_HISTORY_MAX_ITEMS


def test_custom_legacy_history_limit_is_preserved(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"schema_version": 15, "history_max_items": 100}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.history_max_items == 100


def test_overlay_always_on_top_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"overlay_always_on_top": False}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.overlay_always_on_top is False


def test_invalid_json_falls_back_to_defaults(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text("{not-json", encoding="utf-8")

    settings = SettingsStore(settings_path).load()

    assert settings.schema_version == CURRENT_SCHEMA_VERSION
    assert settings.hotkey == DEFAULT_HOTKEY
    assert settings_path.exists() is False
    quarantined = list(tmp_path.glob("settings.json.corrupt.*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "{not-json"


def test_invalid_primary_settings_recovers_from_backup(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text("{not-json", encoding="utf-8")
    backup = {
        "hotkey": "Ctrl+Shift+D",
        "engine": "openai",
    }
    backup_path(settings_path).write_text(json.dumps(backup), encoding="utf-8")

    settings = SettingsStore(settings_path).load()

    assert settings.hotkey == "Ctrl+Shift+D"
    assert settings.engine == "openai"
    restored = json.loads(settings_path.read_text(encoding="utf-8"))
    assert restored["hotkey"] == "Ctrl+Shift+D"
    assert restored["engine"] == "openai"


def test_invalid_enum_values_fall_back_to_defaults(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "model_size": "xxl",
                "engine": "unknown-provider",
                "mode": "live",
                "language_mode": "zz",
                "paste_mode": "invalid",
                "start_beep_tone": "ring",
                "overlay_corner": "middle",
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.model_size == DEFAULT_MODEL_SIZE
    assert settings.engine == DEFAULT_ENGINE
    assert settings.mode == DEFAULT_MODE
    assert settings.language_mode == DEFAULT_LANGUAGE_MODE
    assert settings.paste_mode == DEFAULT_PASTE_MODE
    assert settings.start_beep_tone == DEFAULT_START_BEEP_TONE
    assert settings.overlay_corner == DEFAULT_OVERLAY_CORNER


def test_supported_multilingual_language_is_preserved(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"language_mode": "fr"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.language_mode == "fr"


def test_openai_engine_is_valid(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"engine": "openai"}),
        encoding="utf-8",
    )
    settings = SettingsStore(settings_path).load()
    assert settings.engine == "openai"


def test_webgpu_local_model_is_valid(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"engine": "local", "model_size": "cohere-transcribe-03-2026"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.engine == "local"
    assert settings.model_size == "cohere-transcribe-03-2026"


def test_a_retired_local_model_falls_back_to_the_default(tmp_path):
    """The two raw-graph Granite 4.1 variants were removed on 2026-08-26. A
    settings file that still names one must open on the default model rather
    than failing to build a transcriber."""
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"engine": "local", "model_size": "granite-speech-4.1-2b-nar"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.engine == "local"
    assert settings.model_size == DEFAULT_MODEL_SIZE


def test_a_retired_local_model_says_why_it_was_replaced(tmp_path, caplog):
    """The substitution above must be findable, not silent.

    A user whose selected model disappears sees a different model in Settings
    and nothing anywhere explaining it. The log line is what turns "the app
    changed my model" into an answerable question.
    """
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"engine": "local", "model_size": "granite-speech-4.1-2b-plus"}),
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING, logger="stt_app.settings_store"):
        SettingsStore(settings_path).load()

    messages = [record.getMessage() for record in caplog.records]
    assert any("granite-speech-4.1-2b-plus" in message for message in messages)
    assert any(DEFAULT_MODEL_SIZE in message for message in messages)


def test_a_settings_file_without_a_model_logs_nothing(tmp_path, caplog):
    """A fresh file simply has no model yet; that is not worth a warning."""
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps({"engine": "local"}), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="stt_app.settings_store"):
        settings = SettingsStore(settings_path).load()

    assert settings.model_size == DEFAULT_MODEL_SIZE
    assert caplog.records == []


def test_elevenlabs_engine_is_valid(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"engine": "elevenlabs"}),
        encoding="utf-8",
    )
    settings = SettingsStore(settings_path).load()
    assert settings.engine == "elevenlabs"


def test_openai_model_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "openai_model": "gpt-transcribe",
            }
        ),
        encoding="utf-8",
    )
    settings = SettingsStore(settings_path).load()
    assert settings.openai_model == "gpt-transcribe"


def test_openai_model_invalid_falls_back_to_default(tmp_path):
    # Invalid is a value that is not text; any text is a typed model id and
    # kept (test_remote_typed_models.py).
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"openai_model": ["bad-model"]}),
        encoding="utf-8",
    )
    settings = SettingsStore(settings_path).load()
    assert settings.openai_model == DEFAULT_OPENAI_MODEL


def test_remote_provider_models_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "deepgram_model": "nova-3",
                "assemblyai_model": "universal-2",
                "elevenlabs_model": "scribe_v3",
            }
        ),
        encoding="utf-8",
    )
    settings = SettingsStore(settings_path).load()
    assert settings.deepgram_model == "nova-3"
    assert settings.assemblyai_model == "universal-2"
    assert settings.elevenlabs_model == "scribe_v3"


def test_removed_elevenlabs_model_falls_back_to_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"elevenlabs_model": "scribe_v1"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.elevenlabs_model == DEFAULT_ELEVENLABS_MODEL


def test_legacy_assemblyai_model_falls_back_to_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"assemblyai_model": "nano"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.assemblyai_model == DEFAULT_ASSEMBLYAI_MODEL


@pytest.mark.parametrize("retired", ["universal-3-5-pro", "universal-3-pro"])
def test_the_retired_universal_3_models_move_to_stt_3_7(tmp_path, retired):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"engine": "assemblyai", "assemblyai_model": retired}),
        encoding="utf-8",
    )
    store = SettingsStore(settings_path)

    settings = store.load()

    assert settings.assemblyai_model == "assemblyai-stt-3-7"
    notice = _notice(store)
    assert "AssemblyAI" in notice and retired in notice
    assert "assemblyai-stt-3-7" in notice


def test_invalid_hotkey_falls_back_to_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"hotkey": "TotallyInvalid"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.hotkey == DEFAULT_HOTKEY


def test_invalid_cancel_hotkey_falls_back_to_cancel_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"cancel_hotkey": "TotallyInvalid"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.cancel_hotkey == DEFAULT_CANCEL_HOTKEY


def test_show_overlay_hotkey_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)
    store.save(AppSettings(show_overlay_hotkey="Ctrl+Alt+F10"))

    settings = SettingsStore(settings_path).load()

    assert settings.show_overlay_hotkey == "Ctrl+Alt+F10"


def test_invalid_show_overlay_hotkey_falls_back_to_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "show_overlay_hotkey": "TotallyInvalid",
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.show_overlay_hotkey == DEFAULT_SHOW_OVERLAY_HOTKEY


def test_cleared_show_overlay_hotkey_stays_disabled(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "show_overlay_hotkey": "",
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    # An empty value at the current schema is a deliberate disable and must
    # not be re-defaulted to a key combo.
    assert settings.show_overlay_hotkey == ""


def test_legacy_empty_show_overlay_hotkey_migrates_to_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"schema_version": 20, "show_overlay_hotkey": ""}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    # Schema 20 briefly stored "" for "never configured"; it upgrades to the
    # new on-by-default combo.
    assert settings.show_overlay_hotkey == DEFAULT_SHOW_OVERLAY_HOTKEY


def test_repaste_hotkey_roundtrip_and_invalid_stays_disabled(tmp_path):
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)
    store.save(AppSettings(repaste_hotkey="Ctrl+Alt+F9"))
    assert SettingsStore(settings_path).load().repaste_hotkey == "Ctrl+Alt+F9"

    settings_path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "repaste_hotkey": "TotallyInvalid",
            }
        ),
        encoding="utf-8",
    )

    # The re-paste hotkey has no default combo: invalid values disable it.
    assert SettingsStore(settings_path).load().repaste_hotkey == ""


def test_completion_beep_and_tray_middle_click_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)
    store.save(
        AppSettings(
            completion_beep_enabled=True,
            completion_beep_tone="high",
            tray_middle_click_toggle=False,
        )
    )

    settings = SettingsStore(settings_path).load()

    assert settings.completion_beep_enabled is True
    assert settings.completion_beep_tone == "high"
    assert settings.tray_middle_click_toggle is False


def test_invalid_completion_beep_tone_falls_back_to_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"completion_beep_tone": "airhorn"}),
        encoding="utf-8",
    )

    assert SettingsStore(settings_path).load().completion_beep_tone == "chime"


def test_keep_transcript_in_clipboard_flag_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"keep_transcript_in_clipboard": False}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.keep_transcript_in_clipboard is False


def test_string_false_never_enables_insecure_key_storage(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "allow_insecure_key_storage": "false",
                "offline_mode": "false",
                "vad_enabled": "true",
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.allow_insecure_key_storage is False
    assert settings.offline_mode is False
    assert settings.vad_enabled is True
    assert settings.model_speech_detection_enabled is True


@pytest.mark.parametrize("enabled", [True, False])
def test_legacy_auto_stop_seeds_model_speech_detection(tmp_path, enabled):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"vad_enabled": enabled}), encoding="utf-8")
    store = SettingsStore(path)

    settings = store.load()

    assert settings.vad_enabled is enabled
    assert settings.model_speech_detection_enabled is enabled
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["model_speech_detection_enabled"] is enabled


@pytest.mark.parametrize("auto_stop", [False, True])
def test_explicit_model_speech_detection_stays_independent_of_auto_stop(
    tmp_path, auto_stop
):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.save(
        AppSettings(vad_enabled=auto_stop, model_speech_detection_enabled=not auto_stop)
    )

    settings = SettingsStore(path).load()

    assert settings.vad_enabled is auto_stop
    assert settings.model_speech_detection_enabled is not auto_stop


def test_invalid_boolean_values_fall_back_to_safe_defaults(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "allow_insecure_key_storage": "definitely",
                "save_last_wav": {"unexpected": "object"},
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.allow_insecure_key_storage is DEFAULT_ALLOW_INSECURE_KEY_STORAGE
    assert settings.save_last_wav is DEFAULT_SAVE_LAST_WAV


def test_model_dir_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"model_dir": "C:\\whisper-models"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.model_dir == "C:\\whisper-models"

    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["model_dir"] == "C:\\whisper-models"


def test_numeric_limits_are_clamped_and_invalid_values_fall_back(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "recordings_max_count": "not-an-int",
                "history_max_items": -50,
                "overlay_opacity_percent": 0,
                "vad_energy_threshold": 999,
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.recordings_max_count == DEFAULT_RECORDINGS_MAX_COUNT
    assert settings.history_max_items == 0
    assert settings.overlay_opacity_percent == 25
    assert settings.vad_energy_threshold <= 0.1


@pytest.mark.parametrize(
    ("label", "stored", "expected"),
    [
        (
            "0 is the user's explicit 'keep every recording'",
            RECORDINGS_MAX_COUNT_UNLIMITED,
            RECORDINGS_MAX_COUNT_UNLIMITED,
        ),
        ("a normal count survives untouched", 42, 42),
        ("1 is still a legal count", 1, 1),
        (
            "the ceiling itself is kept",
            RECORDINGS_MAX_COUNT_CEILING,
            RECORDINGS_MAX_COUNT_CEILING,
        ),
        (
            "anything above the ceiling is clamped down to it",
            RECORDINGS_MAX_COUNT_CEILING + 1,
            RECORDINGS_MAX_COUNT_CEILING,
        ),
        ("a huge number is clamped, not accepted", 10**9, RECORDINGS_MAX_COUNT_CEILING),
        (
            "a negative count is garbage, so it lands on the default",
            -1,
            DEFAULT_RECORDINGS_MAX_COUNT,
        ),
        (
            "a large negative count lands there too",
            -(10**9),
            DEFAULT_RECORDINGS_MAX_COUNT,
        ),
        # `int()` truncates toward zero *before* the sign check, so each of
        # these landed on 0 -- "keep every recording" -- from a value the app
        # never writes and the spin box cannot produce.
        (
            "a negative fraction is not a rounded-down unlimited",
            -0.5,
            DEFAULT_RECORDINGS_MAX_COUNT,
        ),
        (
            "a fraction below one is not unlimited either",
            0.9,
            DEFAULT_RECORDINGS_MAX_COUNT,
        ),
        (
            "a fraction is garbage whatever it rounds to",
            1.9,
            DEFAULT_RECORDINGS_MAX_COUNT,
        ),
        ("False is not a retention count", False, DEFAULT_RECORDINGS_MAX_COUNT),
        (
            "and True is not the count 1 it would truncate to",
            True,
            DEFAULT_RECORDINGS_MAX_COUNT,
        ),
        (
            "NaN falls back rather than defeating the clamp",
            float("nan"),
            DEFAULT_RECORDINGS_MAX_COUNT,
        ),
        ("an infinity does too", float("inf"), DEFAULT_RECORDINGS_MAX_COUNT),
        # The shapes that must keep working: a whole number stored as a JSON
        # float, and the numeric strings an edited file can contain.
        ("an integral float is a count", 0.0, RECORDINGS_MAX_COUNT_UNLIMITED),
        ("an integral float above zero too", 10.0, 10),
        ("a numeric string is a count", "0", RECORDINGS_MAX_COUNT_UNLIMITED),
        ("padded whitespace is tolerated", " 0 ", RECORDINGS_MAX_COUNT_UNLIMITED),
        ("a non-zero numeric string", "7", 7),
    ],
)
def test_recordings_max_count_treats_zero_as_unlimited(label, stored, expected):
    """0 means "keep every recording"; a negative value means nothing.

    The negative case is the decision worth pinning: clamping it to 0 would
    read "unlimited" into a value the spin box cannot even produce and would
    switch pruning off silently, so it falls back to the default like every
    other unusable value in `from_dict`.

    The fractions and the booleans are the same decision reached from the
    other side: `int()` truncates toward zero and accepts a bool, so `-0.5`,
    `0.9` and `False` all became 0 and walked around that negative branch
    entirely.
    """
    settings = AppSettings.from_dict({"recordings_max_count": stored})

    assert settings.recordings_max_count == expected, label


def test_recordings_max_count_defaults_when_the_key_is_absent():
    settings = AppSettings.from_dict({})

    assert settings.recordings_max_count == DEFAULT_RECORDINGS_MAX_COUNT


def test_an_unlimited_recordings_count_survives_a_file_round_trip(tmp_path):
    """A stored 0 must come back as 0 rather than being rewritten to 1.

    Every version before this change clamped the field to >= 1 on write, so
    the file the store produces here is the only source a 0 can have -- which
    is why the change needs no schema bump.
    """
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)
    store.save(
        dataclasses.replace(
            store.load(),
            recordings_max_count=RECORDINGS_MAX_COUNT_UNLIMITED,
        )
    )

    persisted = json.loads(settings_path.read_text(encoding="utf-8"))

    assert persisted["recordings_max_count"] == RECORDINGS_MAX_COUNT_UNLIMITED
    reloaded = SettingsStore(settings_path).load()
    assert reloaded.recordings_max_count == RECORDINGS_MAX_COUNT_UNLIMITED


def test_keep_transcript_in_clipboard_defaults_to_false():
    """Clipboard should NOT keep transcript by default (opt-in, not opt-out)."""
    assert DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD is False


@pytest.mark.parametrize("value", [True, False])
def test_the_removed_full_final_setting_loads_quietly_and_leaves_the_file(
    tmp_path, caplog, value
):
    """`streaming_full_final_transcript` re-transcribed a Whisper stream at its
    end and went with Whisper streaming (2026-12-07). A file that still holds
    it loads without a warning the user could not act on, and the key is
    dropped rather than carried as a newer build's setting."""
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "streaming_full_final_transcript": value,
            }
        ),
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING, logger="stt_app.settings_store"):
        settings = SettingsStore(settings_path).load()

    assert caplog.records == []
    assert not hasattr(settings, "streaming_full_final_transcript")
    stored = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "streaming_full_final_transcript" not in stored


def test_immediate_background_insert_defaults_to_false(tmp_path):
    """Continuous queued-insert delivery is opt-in."""
    settings = SettingsStore(tmp_path / "settings.json").load()

    assert settings.immediate_background_insert is False


def test_immediate_background_insert_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"immediate_background_insert": True}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.immediate_background_insert is True


def test_keep_microphone_warm_roundtrip_and_default(tmp_path):
    settings_path = tmp_path / "settings.json"
    assert SettingsStore(settings_path).load().keep_microphone_warm is False

    settings_path.write_text(
        json.dumps({"keep_microphone_warm": True}),
        encoding="utf-8",
    )
    assert SettingsStore(settings_path).load().keep_microphone_warm is True


def test_insert_target_roundtrip_and_validation(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"insert_target": "current_window"}),
        encoding="utf-8",
    )
    assert SettingsStore(settings_path).load().insert_target == "current_window"

    settings_path.write_text(
        json.dumps({"insert_target": "bogus"}),
        encoding="utf-8",
    )
    assert SettingsStore(settings_path).load().insert_target == "recording_window"


def test_corrupt_primary_and_backup_are_both_quarantined(tmp_path):
    settings_path = tmp_path / "settings.json"
    backup_path = tmp_path / "settings.json.bak"
    settings_path.write_text("{not-json", encoding="utf-8")
    backup_path.write_text("{also-not-json", encoding="utf-8")

    SettingsStore(settings_path).load()

    assert settings_path.exists() is False
    assert backup_path.exists() is False
    assert list(tmp_path.glob("settings.json.corrupt.*"))
    assert list(tmp_path.glob("settings.json.bak.corrupt.*"))


def test_custom_vocabulary_defaults_to_empty(tmp_path):
    settings = SettingsStore(tmp_path / "settings.json").load()

    assert settings.custom_vocabulary == ""


def test_custom_vocabulary_roundtrip(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"custom_vocabulary": "Kubernetes, Splunk SOAR"}),
        encoding="utf-8",
    )

    settings = SettingsStore(settings_path).load()

    assert settings.custom_vocabulary == "Kubernetes, Splunk SOAR"

    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["custom_vocabulary"] == "Kubernetes, Splunk SOAR"


def test_save_succeeds_when_backup_write_fails(tmp_path, monkeypatch):
    import stt_app.persistence as persistence_module
    from stt_app.persistence import atomic_write_text as real_atomic_write_text

    settings_path = tmp_path / "settings.json"

    def failing_backup_write(path, text, **kwargs):
        if path.name.endswith(".bak"):
            raise OSError("backup volume unavailable")
        real_atomic_write_text(path, text, **kwargs)

    monkeypatch.setattr(
        persistence_module,
        "atomic_write_text",
        failing_backup_write,
    )

    SettingsStore(settings_path).save(AppSettings())

    assert settings_path.exists() is True


class TestParseCustomVocabulary:
    def test_empty_string_gives_empty_list(self):
        assert parse_custom_vocabulary("") == []

    def test_none_gives_empty_list(self):
        assert parse_custom_vocabulary(None) == []

    def test_splits_on_commas(self):
        assert parse_custom_vocabulary("Kubernetes, Splunk SOAR") == [
            "Kubernetes",
            "Splunk SOAR",
        ]

    def test_splits_on_newlines(self):
        assert parse_custom_vocabulary("Kubernetes\nSplunk SOAR") == [
            "Kubernetes",
            "Splunk SOAR",
        ]

    def test_splits_on_semicolons(self):
        assert parse_custom_vocabulary("Kubernetes; Splunk SOAR") == [
            "Kubernetes",
            "Splunk SOAR",
        ]

    def test_splits_on_mixed_delimiters(self):
        assert parse_custom_vocabulary("Kubernetes,\nSplunk SOAR; Terraform") == [
            "Kubernetes",
            "Splunk SOAR",
            "Terraform",
        ]

    def test_strips_whitespace_around_terms(self):
        assert parse_custom_vocabulary("  Kubernetes  ,  Splunk SOAR  ") == [
            "Kubernetes",
            "Splunk SOAR",
        ]

    def test_drops_empty_entries(self):
        assert parse_custom_vocabulary("Kubernetes,,, Splunk SOAR,") == [
            "Kubernetes",
            "Splunk SOAR",
        ]

    def test_dedupes_case_insensitively_preserving_first_seen_casing(self):
        assert parse_custom_vocabulary("Kubernetes, kubernetes, KUBERNETES") == [
            "Kubernetes",
        ]

    def test_preserves_order(self):
        assert parse_custom_vocabulary("Splunk SOAR, Kubernetes, Terraform") == [
            "Splunk SOAR",
            "Kubernetes",
            "Terraform",
        ]

    def test_caps_at_100_terms(self):
        raw = ", ".join(f"term{i}" for i in range(150))
        result = parse_custom_vocabulary(raw)
        assert len(result) == 100
        assert result[0] == "term0"
        assert result[-1] == "term99"


class TestInputDeviceName:
    def test_defaults_to_system_default(self, tmp_path):
        store = SettingsStore(tmp_path / "settings.json")

        settings = store.load()

        assert settings.input_device_name == ""

    def test_round_trips_selected_device(self, tmp_path):
        settings_path = tmp_path / "settings.json"
        store = SettingsStore(settings_path)
        settings = store.load()

        store.save(
            AppSettings(
                **{
                    **settings.to_dict(),
                    "input_device_name": "Headset Microphone (USB)",
                }
            )
        )

        reloaded = SettingsStore(settings_path).load()
        assert reloaded.input_device_name == "Headset Microphone (USB)"

    def test_strips_whitespace_and_tolerates_null(self, tmp_path):
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps({"input_device_name": "  USB Mic  "}),
            encoding="utf-8",
        )
        assert SettingsStore(settings_path).load().input_device_name == "USB Mic"

        settings_path.write_text(
            json.dumps({"input_device_name": None}),
            encoding="utf-8",
        )
        assert SettingsStore(settings_path).load().input_device_name == ""


def test_older_settings_adopt_the_silence_gate_default(tmp_path, monkeypatch):
    """A stored "off" from before the default flip cannot be a real choice.

    Every older file carries it, and without the gate a silent recording is
    transcribed into invented text on engines that have no no-speech detection.
    """
    monkeypatch.setenv("APPDATA", str(tmp_path))
    path = tmp_path / "stt_app" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"schema_version": 21, "silence_gate_enabled": False}),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()

    assert settings.silence_gate_enabled is True


def test_deliberate_silence_gate_off_is_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    path = tmp_path / "stt_app" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "silence_gate_enabled": False,
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()

    assert settings.silence_gate_enabled is False


def test_a_schema_version_written_as_a_string_still_counts(tmp_path, monkeypatch):
    """`_int_or_none` parses it, so a hand-edited "<current>" is the current
    schema and not an unreadable value that would re-run the migrations (here
    the silence-gate default flip, which would turn a deliberate "off" on)."""
    settings = _load_settings_file(
        tmp_path,
        monkeypatch,
        {
            "schema_version": str(CURRENT_SCHEMA_VERSION),
            "silence_gate_enabled": False,
        },
    )

    assert settings.silence_gate_enabled is False


def test_a_string_schema_version_below_a_migration_still_runs_it(tmp_path, monkeypatch):
    settings = _load_settings_file(
        tmp_path,
        monkeypatch,
        {"schema_version": "21", "silence_gate_enabled": False},
    )

    assert settings.silence_gate_enabled is True


def _load_settings_file(tmp_path, monkeypatch, payload):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    path = tmp_path / "stt_app" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return SettingsStore(path).load()


@pytest.mark.parametrize("schema", [0, 23, CURRENT_SCHEMA_VERSION])
@pytest.mark.parametrize(
    "retired", ["mai-transcribe-2", "mai-transcribe-1.5", "mai-transcribe-1"]
)
@pytest.mark.parametrize("endpoint", ["", "https://res.cognitiveservices.azure.com"])
def test_the_retired_mai_models_load_as_mai_transcribe_2_5(
    tmp_path, monkeypatch, schema, retired, endpoint
):
    """Whatever the schema or the endpoint, no older model is kept."""
    settings = _load_settings_file(
        tmp_path,
        monkeypatch,
        {
            "schema_version": schema,
            "azure_speech_model": retired,
            "azure_endpoint": endpoint,
        },
    )

    assert settings.azure_speech_model == "mai-transcribe-2.5"


@pytest.mark.parametrize("stored", ["mai-transcribe-2", "  MAI-Transcribe-2 "])
def test_a_saved_mai_transcribe_2_moves_once_with_the_notice(tmp_path, stored):
    """The user of Azure is told once; the file already holds the successor, so
    the next load neither moves nor announces anything."""
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "azure",
            "azure_speech_model": stored,
            "azure_endpoint": "https://res.cognitiveservices.azure.com",
        },
    )
    store = SettingsStore(path)

    settings = store.load()

    assert settings.azure_speech_model == "mai-transcribe-2.5"
    assert [
        (m["engine"], m["from"], m["to"]) for m in settings.pending_model_moves
    ] == [("azure", stored.strip(), "mai-transcribe-2.5")]
    assert _notice(store) == (
        f"Azure LLM Speech: {stored.strip()} is no longer offered, "
        "your choice is now mai-transcribe-2.5."
    )
    assert json.loads(path.read_text(encoding="utf-8"))["azure_speech_model"] == (
        "mai-transcribe-2.5"
    )
    store.clear_model_notice(settings.pending_model_moves)
    assert SettingsStore(path).load().pending_model_moves == []


def test_the_azure_move_is_not_announced_to_someone_who_never_used_azure(tmp_path):
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "azure_speech_model": "mai-transcribe-2",
        },
    )

    settings = SettingsStore(path).load()

    assert settings.azure_speech_model == "mai-transcribe-2.5"
    assert settings.pending_model_moves == []


@pytest.mark.parametrize("schema", [0, 24, CURRENT_SCHEMA_VERSION])
@pytest.mark.parametrize(
    "retired", ["gpt-4o-mini-transcribe", "gpt-4o-transcribe", "whisper-1"]
)
def test_the_three_retired_openai_models_load_as_gpt_transcribe(
    tmp_path, monkeypatch, schema, retired
):
    """Files written before `gpt-transcribe` existed carry `gpt-4o-mini-transcribe`
    for everyone; whatever the schema or the key, none of the three is kept."""
    settings = _load_settings_file(
        tmp_path,
        monkeypatch,
        {"schema_version": schema, "openai_model": retired},
    )

    assert settings.openai_model == "gpt-transcribe"


def test_an_openai_model_id_this_build_does_not_know_is_kept(tmp_path, monkeypatch):
    """An older build reading a file a newer one wrote must start, not crash,
    and must not change the user's model: the unknown id is kept as a typed
    one (since 2026-12-07; it used to fall to this build's default)."""
    settings = _load_settings_file(
        tmp_path,
        monkeypatch,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "openai_model": "gpt-transcribe-9",
            "has_openai_key": True,
        },
    )

    assert settings.openai_model == "gpt-transcribe-9"
    assert settings.pending_model_moves == []


def test_local_onnx_device_round_trips_and_rejects_unknown_values(tmp_path):
    """An unknown or hand-edited value must fall back to auto rather than fail
    the load, and a valid one must survive save/load."""
    from dataclasses import replace

    from stt_app.settings_store import normalize_local_onnx_device

    assert normalize_local_onnx_device("cpu") == "cpu"
    assert normalize_local_onnx_device("  DML ") == "dml"
    assert normalize_local_onnx_device("nonsense") == "auto"
    assert normalize_local_onnx_device(None) == "auto"

    store = SettingsStore(tmp_path / "settings.json")
    store.save(replace(store.load(), local_onnx_device="webgpu"))
    assert store.load().local_onnx_device == "webgpu"


def test_the_out_of_the_box_defaults_describe_a_runnable_combination():
    """A fresh install must work without opening Settings once.

    The default model is the multilingual TurboCTC (since v0.15.0; Parakeet v3
    before): a CPU-only model with no Node.js that detects its own language. It
    is also batch-only and offers no explicit language, so the other three
    defaults have to agree with that or the first run starts in a state the app
    itself rejects.
    """
    from stt_app.config import (
        DEFAULT_ENGINE,
        DEFAULT_LANGUAGE_MODE,
        DEFAULT_MODE,
        DEFAULT_MODEL_SIZE,
        GRANITE_CTC_MODEL_SIZE,
        language_modes_for_selection,
        supports_streaming,
    )

    assert DEFAULT_MODEL_SIZE == GRANITE_CTC_MODEL_SIZE
    assert DEFAULT_MODEL_SIZE in VALID_MODEL_SIZES
    # The default model cannot stream, so the default mode must not be streaming.
    assert DEFAULT_MODE == "batch"
    assert not supports_streaming(DEFAULT_ENGINE, DEFAULT_MODEL_SIZE)
    # ... and the default language must be one the model actually offers.
    assert DEFAULT_LANGUAGE_MODE in language_modes_for_selection(
        DEFAULT_ENGINE, DEFAULT_MODEL_SIZE
    )


def test_a_stored_model_is_never_replaced_by_the_new_default(tmp_path):
    """Changing `DEFAULT_MODEL_SIZE` must not touch an existing install.

    The default is only a fallback for an absent key, so someone who chose
    faster-whisper `large-v3` keeps it across the version that moved the default
    to the multilingual TurboCTC, and so does someone who chose Parakeet v3,
    the earlier default.
    """
    from stt_app.config import DEFAULT_MODEL_SIZE

    for model in ("large-v3", "parakeet-tdt-0.6b-v3"):
        assert model != DEFAULT_MODEL_SIZE, "pick a different stand-in below"
        settings_path = tmp_path / f"{model}.json"
        store = SettingsStore(settings_path)
        store.save(dataclasses.replace(store.load(), model_size=model))

        reloaded = SettingsStore(settings_path).load()
        assert reloaded.model_size == model
        assert reloaded.pending_model_moves == []


def test_a_fresh_install_selects_the_default_model_without_any_notice(tmp_path):
    """No settings file: the defaults apply, the model is the default one and
    nothing is announced (nothing moved)."""
    from stt_app.config import DEFAULT_ENGINE, DEFAULT_MODEL_SIZE

    settings = SettingsStore(tmp_path / "settings.json").load()

    assert (settings.engine, settings.model_size) == (
        DEFAULT_ENGINE,
        DEFAULT_MODEL_SIZE,
    )
    assert settings.pending_model_moves == []


def test_faster_whisper_still_defaults_to_a_faster_whisper_model():
    """`LocalFasterWhisperTranscriber` had `DEFAULT_MODEL_SIZE` as its own
    default argument, which now names a model it cannot load."""
    import inspect

    from stt_app.config import FASTER_WHISPER_MODEL_SIZES
    from stt_app.transcriber.local_faster_whisper import (
        LocalFasterWhisperTranscriber,
    )

    default = (
        inspect.signature(LocalFasterWhisperTranscriber.__init__)
        .parameters["model_size"]
        .default
    )

    assert default in FASTER_WHISPER_MODEL_SIZES


@pytest.mark.parametrize(
    ("label", "payload"),
    [
        ("Infinity in an int field", '{"history_max_items": Infinity}'),
        ("an overflowing literal", '{"history_max_items": 1e400}'),
        ("negative Infinity", '{"recordings_max_count": -Infinity}'),
        ("Infinity in the schema version", '{"schema_version": Infinity}'),
        ("Infinity in the opacity", '{"overlay_opacity_percent": Infinity}'),
        ("NaN in an int field", '{"history_max_items": NaN}'),
        ("NaN in a float field", '{"silence_gate_threshold": NaN}'),
        ("NaN in the VAD threshold", '{"vad_energy_threshold": NaN}'),
        (
            "a 400-digit integer in a float field",
            '{"silence_gate_threshold": ' + "9" * 400 + "}",
        ),
        (
            "a 400-digit integer in the VAD threshold",
            '{"vad_energy_threshold": ' + "9" * 400 + "}",
        ),
    ],
)
def test_a_hostile_number_never_escapes_from_dict(label, payload):
    """`OverflowError` is an `ArithmeticError`, not a `ValueError`.

    Naming only the usual two let it out of `from_dict` -- and because the
    file *parsed*, the store had already accepted it as the primary payload,
    so the crash happened past the point where the backup would be read or the
    primary quarantined. `main` calls `load()` before any window exists, which
    makes a packaged build a double-click that does nothing.

    Both directions reach it: `int(float("inf"))` for the four integer fields,
    and `float(<400-digit integer>)` for the two float ones. NaN is the
    sibling case -- it survives `float()` and then defeats the clamp, because
    every comparison against it is False.
    """
    settings = AppSettings.from_dict(json.loads(payload))

    assert 0 <= settings.history_max_items <= 5000, label
    assert (
        RECORDINGS_MAX_COUNT_UNLIMITED
        <= settings.recordings_max_count
        <= RECORDINGS_MAX_COUNT_CEILING
    ), label
    assert 0 <= settings.overlay_opacity_percent <= 100, label
    assert math.isfinite(settings.silence_gate_threshold), label
    assert math.isfinite(settings.vad_energy_threshold), label
    assert isinstance(settings.schema_version, int), label
    # A clamp is not enough for NaN: it must land on the default, not on
    # whichever bound `max`/`min` happened to return first.
    if "NaN" in payload and "silence_gate" in payload:
        assert settings.silence_gate_threshold == DEFAULT_SILENCE_GATE_THRESHOLD
    if "NaN" in payload and "vad_energy" in payload:
        assert settings.vad_energy_threshold == DEFAULT_VAD_ENERGY_THRESHOLD


def test_an_older_build_neither_lowers_the_schema_nor_drops_newer_keys(tmp_path):
    """One `%APPDATA%` file is shared by the release and every source checkout.

    `to_dict` stamped `CURRENT_SCHEMA_VERSION` unconditionally, so running an
    older revision once -- bisecting, verifying a release, checking out `main`
    while a branch has bumped the schema -- rewrote the file with a *lower*
    number. The migrations keyed on `raw_schema_version <` then re-fired on the
    next run of the newer build, and both of them document themselves as
    one-time: a deliberately cleared overlay hotkey came back, and a
    deliberately disabled silence gate turned itself on.
    """
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_SCHEMA_VERSION + 1,
                "a_setting_this_build_does_not_know": "kept",
                "show_overlay_hotkey": "",
                "silence_gate_enabled": False,
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()
    on_disk = json.loads(path.read_text(encoding="utf-8"))

    assert on_disk["schema_version"] == CURRENT_SCHEMA_VERSION + 1, (
        "the recorded schema version went backwards"
    )
    assert on_disk["a_setting_this_build_does_not_know"] == "kept"
    assert settings.show_overlay_hotkey == ""
    assert settings.silence_gate_enabled is False

    # And the newer build reading it back gets the same answer.
    reloaded = SettingsStore(path).load()
    assert reloaded.show_overlay_hotkey == ""
    assert reloaded.silence_gate_enabled is False


def test_a_preserved_unknown_key_survives_an_ordinary_save(tmp_path):
    """Preserving them only on load meant preserving them until the first save.

    Every other caller -- the Settings dialog, the overlay's Pinned button,
    the opacity slider, `set_language_mode` -- calls `save(settings)` with no
    `extra`, and `to_dict()` emits known fields only. So a newer build's
    setting survived being read and was deleted by the next write, which is
    the case the preservation exists for.
    """
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                **AppSettings().to_dict(),
                "a_setting_from_a_newer_build": {"nested": [1, 2]},
            }
        ),
        encoding="utf-8",
    )

    store = SettingsStore(path)
    settings = store.load()
    store.save(dataclasses.replace(settings, overlay_always_on_top=False))

    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["a_setting_from_a_newer_build"] == {"nested": [1, 2]}
    assert on_disk["overlay_always_on_top"] is False


def test_load_stops_rewriting_the_file_once_it_matches(tmp_path):
    """A file with an unknown key was rewritten on every single load.

    The rewrite condition compared the file against `settings.to_dict()`,
    which never contains the unknown keys, so it was structurally true for as
    long as any existed. Each load then wrote the primary *and* refreshed the
    `.bak`, on the Qt thread, destroying the one older copy a backup is for.
    """
    path = tmp_path / "settings.json"
    # Deliberately not in save format: a legacy file, so the first load must
    # still rewrite it.
    path.write_text(
        json.dumps({"hotkey": "Ctrl+Alt+D", "from_a_newer_build": 7}),
        encoding="utf-8",
    )

    store = SettingsStore(path)
    rewrites = []
    for _ in range(4):
        before = path.read_bytes()
        store.load()
        rewrites.append(path.read_bytes() != before)

    assert rewrites == [True, False, False, False], f"load never converged: {rewrites}"
    assert json.loads(path.read_text(encoding="utf-8"))["from_a_newer_build"] == 7


def test_an_unknown_key_can_never_overwrite_a_known_field(tmp_path):
    """`extra` is built as `raw.keys() - payload.keys()`, so it cannot collide.

    Stated as a test because the preservation path writes caller-supplied keys
    into the payload, and a future caller passing a known field name would
    silently bypass every clamp and migration in `from_dict`.
    """
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    settings = AppSettings(history_max_items=42)

    store.save(settings, extra={"history_max_items": 999, "future_key": "kept"})
    on_disk = json.loads(path.read_text(encoding="utf-8"))

    assert on_disk["history_max_items"] == 42
    assert on_disk["future_key"] == "kept"


def test_a_load_that_cannot_rewrite_still_returns_the_settings(tmp_path, monkeypatch):
    """A read-only profile must not stop the app from starting.

    `load` rewrites the file whenever the stored payload differs from the
    normalised one, which is what a schema migration produces on the first
    load after an upgrade. That write is a convenience -- the settings are
    already parsed -- so letting it escape turned a successful read into a
    startup failure: measured, `PermissionError` out of `load()` on settings
    the store had just read correctly, before the first window exists.
    """
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"hotkey": "Ctrl+Alt+D", "engine": "groq"}),
        encoding="utf-8",
    )
    before = path.read_bytes()

    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("stt_app.settings_store.atomic_write_json", refuse)

    settings = SettingsStore(path).load()

    assert settings.hotkey == "Ctrl+Alt+D"
    assert settings.engine == "groq"
    assert path.read_bytes() == before, "the refused write changed the file anyway"


@pytest.mark.parametrize(
    ("label", "stored", "expected"),
    [
        ("True is not the limit 1 it truncated to", True, DEFAULT_HISTORY_MAX_ITEMS),
        ("False is not unlimited", False, DEFAULT_HISTORY_MAX_ITEMS),
        ("a fraction is garbage whatever it rounds to", 1.9, DEFAULT_HISTORY_MAX_ITEMS),
        ("a fraction below one is not unlimited", 0.9, DEFAULT_HISTORY_MAX_ITEMS),
        ("a negative fraction is not unlimited", -0.5, DEFAULT_HISTORY_MAX_ITEMS),
        ("NaN is garbage", float("nan"), DEFAULT_HISTORY_MAX_ITEMS),
        ("an integral float is a limit", 0.0, 0),
        ("a numeric string is a limit", "7", 7),
    ],
)
def test_history_max_items_refuses_what_int_would_have_truncated(
    label, stored, expected
):
    """The sibling of `recordings_max_count`, and here the boolean was the
    destructive value: `True` parsed to a limit of 1, and one dictation at
    that limit deleted every transcript but the newest (measured: 5 lost
    from a hand-edited file)."""
    settings = AppSettings.from_dict({"history_max_items": stored})

    assert settings.history_max_items == expected, label


_A_WEBGPU_MODEL = "cohere-transcribe-03-2026"
_NEMOTRON = "nemotron-3.5-asr-streaming-0.6b-int4"


@pytest.mark.parametrize(
    ("label", "stored", "expected"),
    [
        (
            "a measured device for a device-aware model",
            {_A_WEBGPU_MODEL: "cpu"},
            {_A_WEBGPU_MODEL: "cpu"},
        ),
        ("Nemotron is device-aware too", {_NEMOTRON: "dml"}, {_NEMOTRON: "dml"}),
        (
            "case and padding are normalized",
            {_A_WEBGPU_MODEL: " CPU "},
            {_A_WEBGPU_MODEL: "cpu"},
        ),
        (
            "a CPU-only model has no device to prefer",
            {"parakeet-tdt-0.6b-v3": "cpu"},
            {},
        ),
        ("faster-whisper is not in the picker", {"large-v3": "cpu"}, {}),
        ("an unknown model name", {"made-up": "cpu"}, {}),
        ("a device no case can report", {_A_WEBGPU_MODEL: "cuda"}, {}),
        ("an empty device", {_A_WEBGPU_MODEL: ""}, {}),
        ("a boolean is not a device", {_A_WEBGPU_MODEL: True}, {}),
        ("a number is not a device", {_A_WEBGPU_MODEL: 1}, {}),
        ("a list is not a device", {_A_WEBGPU_MODEL: ["cpu"]}, {}),
        ("a nested dict is not a device", {_A_WEBGPU_MODEL: {"device": "cpu"}}, {}),
        ("null is not a device", {_A_WEBGPU_MODEL: None}, {}),
        ("a null key", {None: "cpu"}, {}),
        ("a non-string key", {7: "cpu"}, {}),
        ("the map itself is a list", ["cpu"], {}),
        ("the map itself is a string", "cpu", {}),
        ("the map itself is null", None, {}),
        ("the map itself is a number", 3, {}),
        ("the map itself is a boolean", True, {}),
        (
            "one good entry survives beside garbage",
            {_A_WEBGPU_MODEL: "dml", "large-v3": "cpu", 7: "cpu"},
            {_A_WEBGPU_MODEL: "dml"},
        ),
    ],
)
def test_the_measured_device_map_keeps_only_what_it_can_act_on(label, stored, expected):
    """It is read from a JSON file a user can edit and a newer build can have
    written, and it decides which device a model loads on -- so anything that
    is not a device-aware model name mapped to a device a benchmark case can
    report is dropped rather than carried."""
    from stt_app.settings_store import normalize_onnx_auto_preferred_devices

    assert normalize_onnx_auto_preferred_devices(stored) == expected, label


def test_the_measured_device_map_is_a_new_sorted_object_every_time():
    """`dataclasses.replace` shares the reference between snapshots, so the
    normalizer must never hand back the caller's own dict: mutating it in place
    would change every snapshot that still holds it, including the baseline the
    settings dialog diffs against."""
    from stt_app.settings_store import normalize_onnx_auto_preferred_devices

    source = {_NEMOTRON: "cpu", _A_WEBGPU_MODEL: "dml"}
    normalized = normalize_onnx_auto_preferred_devices(source)

    assert normalized is not source
    assert list(normalized) == sorted(normalized), "keys are not sorted"
    normalized[_A_WEBGPU_MODEL] = "cpu"
    assert source[_A_WEBGPU_MODEL] == "dml"


def test_the_measured_device_map_round_trips_and_defaults_to_empty(tmp_path):
    from dataclasses import replace

    store = SettingsStore(tmp_path / "settings.json")
    assert store.load().onnx_auto_preferred_devices == {}

    store.save(
        replace(
            store.load(),
            onnx_auto_preferred_devices={_A_WEBGPU_MODEL: "cpu"},
        )
    )
    assert store.load().onnx_auto_preferred_devices == {_A_WEBGPU_MODEL: "cpu"}
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))[
        "onnx_auto_preferred_devices"
    ] == {_A_WEBGPU_MODEL: "cpu"}


def test_a_settings_file_without_the_measured_device_map_still_loads(tmp_path):
    """No schema bump: an absent key is simply "nothing measured yet"."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hotkey": "Ctrl+Alt+D"}), encoding="utf-8")

    settings = SettingsStore(path).load()

    assert settings.onnx_auto_preferred_devices == {}
    assert settings.hotkey == "Ctrl+Alt+D"


def test_a_damaged_measured_device_map_does_not_fail_the_load(tmp_path):
    """The whole file is read for it, so one hand-edited value must cost that
    value and never every other setting in the file."""
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"hotkey": "Ctrl+Alt+D", "onnx_auto_preferred_devices": "cpu"}),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()

    assert settings.onnx_auto_preferred_devices == {}
    assert settings.hotkey == "Ctrl+Alt+D"


@pytest.mark.parametrize(
    ("label", "model", "policy", "stored", "expected"),
    [
        (
            "the Node runtime takes the measured device",
            _A_WEBGPU_MODEL,
            "auto",
            {_A_WEBGPU_MODEL: "cpu"},
            "cpu",
        ),
        ("Nemotron takes it too", _NEMOTRON, "auto", {_NEMOTRON: "cpu"}, "cpu"),
        ("nothing measured", _A_WEBGPU_MODEL, "auto", {}, ""),
        ("measured for another model", _A_WEBGPU_MODEL, "auto", {_NEMOTRON: "cpu"}, ""),
        (
            "already the first device of the chain",
            _A_WEBGPU_MODEL,
            "auto",
            {_A_WEBGPU_MODEL: "webgpu"},
            "",
        ),
        (
            "Nemotron cannot reach WebGPU at all",
            _NEMOTRON,
            "auto",
            {_NEMOTRON: "webgpu"},
            "",
        ),
        (
            "Nemotron's chain already starts with DirectML",
            _NEMOTRON,
            "auto",
            {_NEMOTRON: "dml"},
            "",
        ),
        ("a pinned device wins", _A_WEBGPU_MODEL, "cpu", {_A_WEBGPU_MODEL: "dml"}, ""),
        ("a pinned GPU wins", _A_WEBGPU_MODEL, "gpu", {_A_WEBGPU_MODEL: "cpu"}, ""),
        (
            "a CPU-only model has no device",
            "parakeet-tdt-0.6b-v3",
            "auto",
            {"parakeet-tdt-0.6b-v3": "cpu"},
            "",
        ),
        ("faster-whisper has no device", "large-v3", "auto", {"large-v3": "cpu"}, ""),
    ],
)
def test_the_preferred_device_answers_for_the_selected_model(
    label, model, policy, stored, expected
):
    """One reader for "what does `auto` start with right now", so the factory,
    the controller's identity and the note under the picker cannot disagree."""
    from stt_app.settings_store import preferred_onnx_device

    settings = AppSettings(
        engine="local",
        model_size=model,
        local_onnx_device=policy,
        onnx_auto_preferred_devices=stored,
    )

    assert preferred_onnx_device(settings) == expected, label


def test_the_preferred_device_survives_settings_without_the_field():
    """The factory reaches it with `SimpleNamespace` settings in tests and with
    an older snapshot in a running app."""
    from types import SimpleNamespace

    from stt_app.settings_store import preferred_onnx_device

    assert (
        preferred_onnx_device(
            SimpleNamespace(engine="local", model_size=_A_WEBGPU_MODEL)
        )
        == ""
    )
    assert preferred_onnx_device(SimpleNamespace()) == ""


@pytest.mark.parametrize(
    ("provider", "endpoint"),
    [
        ("azure", "a-resource"),
        ("custom", "https://a.example.invalid/v1"),
    ],
)
def test_an_invalid_legacy_route_does_not_authorize_a_new_server(
    tmp_path, provider, endpoint
):
    store = SettingsStore(tmp_path / "settings.json")
    initial = AppSettings()
    edited = dataclasses.replace(initial, **{f"{provider}_endpoint": endpoint})
    store.save(edited.with_legacy_key_routes(initial))
    assert not store.load().allows_legacy_endpoint_key(provider, endpoint)


def test_the_custom_endpoint_settings_round_trip_and_default(tmp_path):
    from stt_app.settings_store import apply_engine_model_selection

    store = SettingsStore(tmp_path / "settings.json")
    saved = AppSettings(
        engine="custom",
        custom_endpoint="https://llm-gateway.example.com/v1",
        custom_model="gemini-2.5-flash",
        custom_api_mode="chat",
        custom_key_command="token-helper --print",
        has_custom_key=True,
    )
    store.save(saved)
    assert store.load() == saved
    assert "custom_api_key" not in json.loads(
        (tmp_path / "settings.json").read_text(encoding="utf-8")
    )

    defaults = AppSettings.from_dict({})
    assert (
        defaults.custom_endpoint,
        defaults.custom_model,
        defaults.custom_api_mode,
        defaults.custom_key_command,
        defaults.has_custom_key,
    ) == ("", "", "transcriptions", "", False)

    damaged = AppSettings.from_dict(
        {"custom_api_mode": "grpc", "custom_endpoint": None, "custom_model": ["x"]}
    )
    assert damaged.custom_api_mode == "transcriptions"
    assert damaged.custom_endpoint == ""
    assert damaged.custom_model == ""

    # Free text: any model id is taken, it is not checked against a list.
    picked = apply_engine_model_selection(defaults, "custom", " my/model ")
    assert picked.custom_model == "my/model"


def test_the_custom_endpoint_model_list_round_trips_in_order(tmp_path, monkeypatch):
    """The list the last Refresh returned, kept in the endpoint's order; a
    hand-edited file can hold anything, and only model ids survive."""
    store = SettingsStore(tmp_path / "settings.json")
    saved = AppSettings(custom_models=("whisper-1", "gemini-2.5-flash"))
    store.save(saved)
    rewrites: list[AppSettings] = []
    monkeypatch.setattr(
        store, "save", lambda settings, **_kw: rewrites.append(settings)
    )
    assert store.load() == saved
    # `load` rewrites a file that differs from what a save would write; the
    # tuple against JSON's list made that every single load.
    assert rewrites == []
    stored = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert stored["custom_models"] == ["whisper-1", "gemini-2.5-flash"]

    assert AppSettings.from_dict({}).custom_models == ()
    damaged = AppSettings.from_dict(
        {"custom_models": [" a ", "", None, 3, "a", ["b"], "b"]}
    )
    assert damaged.custom_models == ("a", "b")
    assert AppSettings.from_dict({"custom_models": "a,b"}).custom_models == ()


def test_a_model_list_is_offered_only_for_the_base_url_that_listed_it():
    """Save API Keys writes a new base URL without the list; the list of the
    previous endpoint must not then pass for the new one's."""
    from dataclasses import replace

    from stt_app.settings_store import listed_custom_models

    listed = AppSettings(
        custom_endpoint="http://a.example/v1/",
        custom_models=("m",),
        custom_models_endpoint=" http://a.example/v1",
    )
    assert listed_custom_models(listed) == ("m",)
    assert listed_custom_models(replace(listed, custom_endpoint="http://b/v1")) == ()
    # A list saved before the endpoint was recorded belongs to no URL.
    assert listed_custom_models(replace(listed, custom_models_endpoint="")) == ()


def test_the_data_residency_regions_round_trip_and_default_to_the_vendor_host(
    tmp_path,
):
    """`assemblyai_region` is "auto", "us" or "eu"; `deepgram_region` is
    "global" or "eu". The default is each vendor's default endpoint.

    A file written before the setting existed carries neither key and must
    keep sending to the hosts it always used; a value this build does not
    know falls back to the default rather than reaching a provider.
    """
    store = SettingsStore(tmp_path / "settings.json")
    saved = AppSettings(assemblyai_region="eu", deepgram_region="eu")
    store.save(saved)
    assert store.load() == saved

    older = AppSettings.from_dict({"schema_version": 25})
    assert (older.assemblyai_region, older.deepgram_region) == ("auto", "global")

    us_only = AppSettings.from_dict(
        {"assemblyai_region": "us", "deepgram_region": "us"}
    )
    # Deepgram documents no US-only endpoint, so "us" is not one of its values.
    assert (us_only.assemblyai_region, us_only.deepgram_region) == ("us", "global")

    shouting = AppSettings.from_dict(
        {"assemblyai_region": " EU ", "deepgram_region": "Eu"}
    )
    assert (shouting.assemblyai_region, shouting.deepgram_region) == ("eu", "eu")

    damaged = AppSettings.from_dict(
        {"assemblyai_region": "mars", "deepgram_region": ["eu"]}
    )
    assert (damaged.assemblyai_region, damaged.deepgram_region) == ("auto", "global")


def test_the_soniox_fields_round_trip(tmp_path):
    """Model, region and key flag of Soniox: an older file carries none of
    them (no schema bump); an unknown region falls back to the default, an
    unknown model id is kept as typed."""
    store = SettingsStore(tmp_path / "settings.json")
    saved = AppSettings(
        engine="soniox",
        soniox_model="stt-async-v6",
        soniox_region="eu",
        has_soniox_key=True,
    )
    store.save(saved)
    assert store.load() == saved

    older = AppSettings.from_dict({"schema_version": 25})
    assert (older.soniox_model, older.soniox_region) == ("stt-async-v6", "us")
    assert not older.has_soniox_key

    damaged = AppSettings.from_dict(
        {"soniox_model": "stt-async-v5", "soniox_region": "EU2"}
    )
    assert (damaged.soniox_model, damaged.soniox_region) == ("stt-async-v5", "us")
    assert AppSettings.from_dict({"soniox_model": 5}).soniox_model == "stt-async-v6"
    assert AppSettings.from_dict({"soniox_region": " JP "}).soniox_region == "jp"


def test_the_meta_fields_round_trip(tmp_path):
    """Model and key flag of Meta's engine: an older file carries neither (no
    schema bump); a model this build does not offer is kept as typed, a
    blank one is the default."""
    store = SettingsStore(tmp_path / "settings.json")
    saved = AppSettings(
        engine="meta", meta_model="muse-voice-transcribe-1.0", has_meta_key=True
    )
    store.save(saved)
    assert store.load() == saved

    older = AppSettings.from_dict({"schema_version": 25})
    assert older.meta_model == "muse-voice-transcribe-1.0"
    assert not older.has_meta_key
    assert AppSettings.from_dict({"meta_model": "muse-2"}).meta_model == "muse-2"
    assert AppSettings.from_dict({"meta_model": " "}).meta_model == (
        "muse-voice-transcribe-1.0"
    )


def test_the_openrouter_fields_round_trip(tmp_path):
    """Model, listed models and key flag of the OpenRouter engine: an older
    file carries none of them (no schema bump); the model is free text with a
    default, and the list is a JSON list (a tuple never equals one, which
    rewrote the file on every load)."""
    store = SettingsStore(tmp_path / "settings.json")
    saved = AppSettings(
        engine="openrouter",
        openrouter_model="google/chirp-3",
        openrouter_models=("openai/gpt-transcribe", "google/chirp-3"),
        has_openrouter_key=True,
    )
    store.save(saved)
    assert store.load() == saved
    raw = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert raw["openrouter_models"] == ["openai/gpt-transcribe", "google/chirp-3"]

    older = AppSettings.from_dict({"schema_version": 25})
    assert older.openrouter_model == "openai/gpt-transcribe"
    assert older.openrouter_models == ()
    assert not older.has_openrouter_key

    damaged = AppSettings.from_dict(
        {"openrouter_model": "  ", "openrouter_models": ["a/b", 3, "", None, "a/b"]}
    )
    assert damaged.openrouter_model == "openai/gpt-transcribe"
    assert damaged.openrouter_models == ("a/b",)
    assert AppSettings.from_dict({"openrouter_models": "x"}).openrouter_models == ()


def test_listed_models_reads_each_engines_own_list():
    from stt_app.settings_store import listed_models

    settings = AppSettings(
        custom_endpoint="http://x/v1",
        custom_models=("c1",),
        custom_models_endpoint="http://x/v1",
        openrouter_models=("o1", "o2"),
    )
    assert listed_models(settings, "custom") == ("c1",)
    assert listed_models(settings, "openrouter") == ("o1", "o2")
    assert listed_models(settings, "openai") == ()


def test_the_speechmatics_and_mistral_fields_round_trip(tmp_path):
    """Model, region and key flag of the two engines added on 2026-10-01: an
    older file carries none of them (no schema bump); an unknown region falls
    back to the default, an unknown model id is kept as typed, a retired one
    moves."""
    store = SettingsStore(tmp_path / "settings.json")
    saved = AppSettings(
        engine="speechmatics",
        speechmatics_model="enhanced",
        speechmatics_region="us1",
        has_speechmatics_key=True,
        mistral_model="voxtral-mini-transcribe-3-0",
        has_mistral_key=True,
    )
    store.save(saved)
    assert store.load() == saved

    older = AppSettings.from_dict({"schema_version": 25})
    assert (older.speechmatics_model, older.speechmatics_region) == ("melia-1", "eu1")
    assert older.mistral_model == "voxtral-mini-transcribe-3-0"
    assert not older.has_speechmatics_key and not older.has_mistral_key

    damaged = AppSettings.from_dict(
        {
            "speechmatics_model": "ultra",
            "speechmatics_region": "EU2",
            "mistral_model": "voxtral-mini-2602",
        }
    )
    assert (damaged.speechmatics_model, damaged.speechmatics_region) == (
        "ultra",
        "eu1",
    )
    assert damaged.mistral_model == "voxtral-mini-transcribe-3-0"
    assert (
        AppSettings.from_dict({"speechmatics_region": " AU1 "}).speechmatics_region
        == "au1"
    )


@pytest.mark.parametrize(
    ("engine", "field", "model"),
    [
        ("speechmatics", "speechmatics_model", "enhanced"),
        ("mistral", "mistral_model", "voxtral-small-transcribe-3"),
        ("meta", "meta_model", "muse-voice-transcribe-1.0"),
        ("soniox", "soniox_model", "stt-async-v6"),
        ("openrouter", "openrouter_model", "google/chirp-3"),
        ("gemini", "gemini_model", "gemini-transcribe-1"),
    ],
)
def test_the_new_engines_take_a_model_selection(engine, field, model):
    from stt_app.settings_store import apply_engine_model_selection

    chosen = apply_engine_model_selection(AppSettings(), engine, model)
    assert getattr(chosen, field) == model


def test_a_plaintext_key_of_the_new_engines_is_never_written(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    store.save(
        AppSettings(),
        extra={
            "speechmatics_api_key": "s",
            "mistral_api_key": "m",
            "meta_api_key": "x",
            "soniox_api_key": "z",
            "openrouter_api_key": "y",
            "gemini_api_key": "g",
        },
    )
    raw = (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert "speechmatics_api_key" not in raw
    assert "mistral_api_key" not in raw
    assert "meta_api_key" not in raw
    assert "soniox_api_key" not in raw
    assert "openrouter_api_key" not in raw
    assert "gemini_api_key" not in raw


_RETIRED = {"openai": {"gpt-4o-transcribe": "gpt-transcribe"}}


def _write_settings(tmp_path, values):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("vocabulary", "mentioned"),
    [("Kubernetes, Splunk", True), ("", False), ("   ", False)],
)
def test_standard_with_a_vocabulary_says_melia_ignores_it(
    tmp_path, vocabulary, mentioned
):
    # Melia 1 has no custom dictionary and the move keeps the cheaper Melia 1,
    # so only a user who had a vocabulary is told, and told what to pick.
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "speechmatics",
            "speechmatics_model": "standard",
            "custom_vocabulary": vocabulary,
        },
    )
    store = SettingsStore(path)

    assert store.load().speechmatics_model == "melia-1"

    notice = _notice(store)
    assert "standard is no longer offered" in notice
    assert ("does not use your custom vocabulary" in notice) is mentioned
    assert ("Enhanced" in notice) is mentioned


def _notice(store, *, successor_on_disk=False, offline_mode=False):
    """The tray text of the moves `store` still holds, as `main` builds it."""
    return "\n".join(
        text
        for text, _moves in model_move_notices(
            store.load().pending_model_moves,
            successor_on_disk=successor_on_disk,
            offline_mode=offline_mode,
        )
    )


def _local_retirement_store(tmp_path, **extra):
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "model_size": "granite-speech-4.1-2b",
            **extra,
        },
    )
    return SettingsStore(path)


def test_the_local_notice_says_the_successor_is_downloading_and_how_big_it_is(
    tmp_path,
):
    notice = _notice(_local_retirement_store(tmp_path))

    assert "IBM Granite Speech 4.1 2B is no longer offered" in notice
    assert "your choice is now IBM Granite Speech 5.0 2B" in notice
    assert "Downloading it now (~1.73 GB)" in notice
    assert "dictation works when it is done" in notice
    assert "granite-speech" not in notice
    assert "docs/" not in notice


def test_the_local_notice_in_offline_mode_says_where_to_download(tmp_path):
    notice = _notice(_local_retirement_store(tmp_path), offline_mode=True)

    assert "your choice is now IBM Granite Speech 5.0 2B" in notice
    assert f'"{NEVER_DOWNLOAD_LABEL}" is on' in notice
    assert "Settings > Models" in notice
    assert "~1.73 GB" in notice
    assert "ownloading" not in notice


@pytest.mark.parametrize("offline_mode", [False, True])
def test_the_local_notice_adds_nothing_when_the_successor_is_on_disk(
    tmp_path, offline_mode
):
    notice = _notice(
        _local_retirement_store(tmp_path),
        successor_on_disk=True,
        offline_mode=offline_mode,
    )

    assert notice == (
        "Local (on this PC): IBM Granite Speech 4.1 2B is no longer offered, "
        "your choice is now IBM Granite Speech 5.0 2B."
    )


def _notices(store, *, successor_on_disk=False, offline_mode=False):
    return model_move_notices(
        store.load().pending_model_moves,
        successor_on_disk=successor_on_disk,
        offline_mode=offline_mode,
    )


def test_a_local_and_a_remote_notice_that_fit_share_one_balloon(tmp_path):
    from stt_app.config import TRAY_MESSAGE_MAX_CHARS

    store = _local_retirement_store(
        tmp_path, openai_model="whisper-1", has_openai_key=True
    )
    notices = _notices(store, successor_on_disk=True)

    assert len(notices) == 1
    text, moves = notices[0]
    assert len(text) <= TRAY_MESSAGE_MAX_CHARS
    assert [m["engine"] for m in moves] == ["local", "openai"]


@pytest.mark.parametrize("offline_mode", [False, True])
@pytest.mark.parametrize("retired", sorted(RETIRED_LOCAL_MODEL_SUCCESSORS.items()))
def test_a_notice_is_never_cut_off_by_the_tray(tmp_path, retired, offline_mode):
    """`win_tray_icon` truncates a balloon at 255 characters, mid-word. When the
    local and the cloud notice do not fit together they are two notices (shown
    one after the other); each fits, and every move is in exactly one of them."""
    from stt_app.config import TRAY_MESSAGE_MAX_CHARS

    old, _new = retired
    store = _local_retirement_store(
        tmp_path,
        model_size=old,
        speechmatics_model="standard",
        speechmatics_region="eu1",
        custom_vocabulary="Kubernetes",
        has_speechmatics_key=True,
        openai_model="whisper-1",
        has_openai_key=True,
    )
    notices = _notices(store, offline_mode=offline_mode)

    assert all(len(text) <= TRAY_MESSAGE_MAX_CHARS for text, _ in notices)
    shown = [(m["engine"], m["from"]) for _, moves in notices for m in moves]
    assert sorted(shown) == sorted(
        (m["engine"], m["from"]) for m in store.load().pending_model_moves
    )
    assert len(shown) == len(set(shown))
    assert notices[0][1][0]["engine"] == "local"
    # No notice ends in the middle of a sentence.
    assert all(text.rstrip().endswith((".", ")")) for text, _ in notices)
    if old == "parakeet-tdt-0.6b-v3-ultra":
        # The longest pair (189 + 167 characters) cannot share a balloon.
        assert len(notices) == 2
    # Two notices only where one would be cut off.
    joined = "\n".join(text for text, _ in notices)
    assert (len(notices) == 1) == (len(joined) <= TRAY_MESSAGE_MAX_CHARS)


def test_a_notice_not_yet_shown_survives_a_start_that_is_closed_first(tmp_path):
    """The load that moves the model rewrites the file, but the balloon appears
    2-27 s later. The pending move stays in the file until `clear_model_notice`
    (called after `showMessage`), so a start closed in between announces it at
    the next one -- once."""
    first = _local_retirement_store(tmp_path)
    assert first.load().model_size == "granite-speech-5.0-2b"
    # No clear: the app was closed before the tray showed the notice.

    second = SettingsStore(first.path)
    assert second.load().model_size == "granite-speech-5.0-2b"
    assert [m["to"] for m in second.load().pending_model_moves] == [
        "granite-speech-5.0-2b"
    ]
    second.clear_model_notice()

    third = SettingsStore(first.path)
    assert third.load().pending_model_moves == []


def test_a_retired_id_with_stray_blanks_is_treated_alike_everywhere(tmp_path):
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "model_size": " base ",
        },
    )
    store = SettingsStore(path)

    assert store.load().model_size == "large-v3-turbo"
    assert [m["from"] for m in store.load().pending_model_moves] == ["base"]


def test_a_damaged_pending_move_is_dropped(tmp_path):
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "pending_model_moves": ["x", {"engine": "local"}, 3],
        },
    )

    assert SettingsStore(path).load().pending_model_moves == []


def test_a_retired_model_choice_moves_once_and_is_announced_once(tmp_path, monkeypatch):
    monkeypatch.setattr("stt_app.settings_store.RETIRED_REMOTE_MODELS", _RETIRED)
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "openai",
            "openai_model": "gpt-4o-transcribe",
        },
    )

    store = SettingsStore(path)
    settings = store.load()

    assert settings.openai_model == "gpt-transcribe"
    notice = _notice(store)
    assert "OpenAI" in notice
    assert "gpt-4o-transcribe" in notice
    assert "gpt-transcribe" in notice
    store.clear_model_notice()
    assert store.load().pending_model_moves == []
    # The move is written back, so the next start has nothing to announce.
    assert json.loads(path.read_text(encoding="utf-8"))["openai_model"] == (
        "gpt-transcribe"
    )
    again = SettingsStore(path)
    assert again.load().openai_model == "gpt-transcribe"
    assert again.load().pending_model_moves == []


@pytest.mark.parametrize(
    ("engine", "has_key", "show_notice"),
    [("gemini", False, True), ("local", True, True), ("local", False, False)],
)
def test_gemini_migration_only_rewrites_the_direct_model(
    tmp_path, engine, has_key, show_notice
):
    old = "gemini-3.5-transcribe"
    new = "gemini-transcribe-1"
    router_model = f"google/{old}"
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": engine,
            "has_gemini_key": has_key,
            "gemini_model": f" {old.upper()} ",
            "openrouter_model": router_model,
            "custom_model": old,
        },
    )
    store = SettingsStore(path)

    assert store.load().gemini_model == new
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["gemini_model"] == new
    assert stored["openrouter_model"] == router_model
    assert stored["custom_model"] == old

    restarted = SettingsStore(path)
    expected_notice = (
        f"Google Gemini: {old.upper()} is no longer offered, your choice is now {new}."
    )
    assert _notice(restarted) == (expected_notice if show_notice else "")
    restarted.clear_model_notice()
    reloaded = SettingsStore(path).load()
    assert reloaded.gemini_model == new
    assert reloaded.pending_model_moves == []


def test_a_retired_model_of_an_engine_in_use_by_key_is_announced(tmp_path, monkeypatch):
    monkeypatch.setattr("stt_app.settings_store.RETIRED_REMOTE_MODELS", _RETIRED)
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "has_openai_key": True,
            "openai_model": "gpt-4o-transcribe",
        },
    )

    store = SettingsStore(path)

    assert store.load().openai_model == "gpt-transcribe"
    assert "OpenAI" in _notice(store)


def test_a_retired_model_of_an_unused_engine_moves_without_a_notice(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("stt_app.settings_store.RETIRED_REMOTE_MODELS", _RETIRED)
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "openai_model": "gpt-4o-transcribe",
        },
    )

    store = SettingsStore(path)

    assert store.load().openai_model == "gpt-transcribe"
    assert store.load().pending_model_moves == []


def test_a_damaged_model_id_falls_to_the_default_without_a_notice(
    tmp_path, monkeypatch
):
    # Damage is a value that is not a string: any text is a model id the
    # user may have typed, kept as written (test_remote_typed_models.py).
    monkeypatch.setattr("stt_app.settings_store.RETIRED_REMOTE_MODELS", _RETIRED)
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "openai",
            "openai_model": 42,
        },
    )

    store = SettingsStore(path)

    assert store.load().openai_model == DEFAULT_OPENAI_MODEL
    assert store.load().pending_model_moves == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("microsoft/mai-transcribe-1.5", "microsoft/mai-transcribe-2.5"),
        ("microsoft/mai-transcribe-2", "microsoft/mai-transcribe-2.5"),
        ("openai/whisper-1", "openai/gpt-transcribe"),
        ("openai/gpt-4o-transcribe", "openai/gpt-transcribe"),
    ],
)
def test_openrouter_migrates_the_saved_choice_and_cleans_the_cached_list(
    tmp_path, old, new
):
    retained = [new, "openai/gpt-4o-mini-transcribe", "Vendor/New-ASR"]
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "openrouter",
            "openrouter_model": f" {old.upper()} ",
            "openrouter_models": [old, *retained],
            "custom_model": old,
            "custom_models": [old],
        },
    )
    store = SettingsStore(path)

    loaded = store.load()
    assert loaded.openrouter_model == new
    assert loaded.openrouter_models == tuple(retained)
    assert loaded.custom_model == old
    assert loaded.custom_models == (old,)
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["openrouter_model"] == new
    assert persisted["openrouter_models"] == retained
    restarted = SettingsStore(path)
    expected = (
        f"OpenRouter: {old.upper()} is no longer offered, your choice is now {new}."
    )
    assert _notice(restarted) == expected
    restarted.clear_model_notice()
    assert SettingsStore(path).load().pending_model_moves == []


def _retired_moves():
    from stt_app.config import RETIRED_REMOTE_MODELS

    return [
        (engine, old, new)
        for engine, moves in RETIRED_REMOTE_MODELS.items()
        for old, new in moves.items()
    ]


@pytest.mark.parametrize(("engine", "old", "new"), _retired_moves())
def test_every_retired_model_moves_to_an_offered_successor(tmp_path, engine, old, new):
    from stt_app.config import REMOTE_MODEL_ROSTERS, offered_listed_model
    from stt_app.settings_store import _REMOTE_MODEL_FIELDS

    if engine == "openrouter":
        assert not offered_listed_model(engine, old)
        assert offered_listed_model(engine, new)
    else:
        offered = REMOTE_MODEL_ROSTERS[engine]
        assert old not in offered
        assert new in offered
    field = _REMOTE_MODEL_FIELDS[engine]
    path = _write_settings(
        tmp_path,
        {"schema_version": CURRENT_SCHEMA_VERSION, "engine": engine, field: old},
    )
    store = SettingsStore(path)

    assert getattr(store.load(), field) == new
    assert old in _notice(store)


def _local_retired_moves():
    from stt_app.config import RETIRED_LOCAL_MODEL_SUCCESSORS

    return sorted(RETIRED_LOCAL_MODEL_SUCCESSORS.items())


@pytest.mark.parametrize(("old", "new"), _local_retired_moves())
def test_a_retired_local_model_moves_once_saved_and_announced(tmp_path, old, new):
    from stt_app.config import VALID_MODEL_SIZES

    assert old not in VALID_MODEL_SIZES
    assert new in VALID_MODEL_SIZES
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "model_size": old,
        },
    )

    store = SettingsStore(path)
    assert store.load().model_size == new
    notice = _notice(store)
    assert "Local (on this PC)" in notice
    assert local_model_short_label(old) in notice
    assert local_model_short_label(new) in notice
    assert old not in notice or old == local_model_short_label(old)
    assert "is no longer offered, your choice is now" in notice
    store.clear_model_notice()
    assert store.load().pending_model_moves == []
    assert json.loads(path.read_text(encoding="utf-8"))["model_size"] == new
    again = SettingsStore(path)
    assert again.load().model_size == new
    assert again.load().pending_model_moves == []


def test_whisper_small_is_retired_and_its_old_predecessors_skip_it(tmp_path):
    """Whisper `small` moves to `large-v3-turbo`, the same family with the same
    languages; `tiny` and `base`, which moved to `small` before, move there in
    one step (a chain would leave a saved `tiny` on a model nobody offers)."""
    from stt_app.config import (
        FASTER_WHISPER_MODEL_SIZES,
        MODEL_REPO_MAP,
        RETIRED_LOCAL_MODEL_REPOS,
    )

    assert "small" not in FASTER_WHISPER_MODEL_SIZES
    assert "small" not in MODEL_REPO_MAP
    # The Models tab finds the folder still on disk by this name.
    assert RETIRED_LOCAL_MODEL_REPOS["small"] == "Systran/faster-whisper-small"
    for old in ("tiny", "base", "small"):
        assert RETIRED_LOCAL_MODEL_SUCCESSORS[old] == "large-v3-turbo"
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "model_size": "small",
        },
    )

    store = SettingsStore(path)

    assert store.load().model_size == "large-v3-turbo"
    assert _notice(store).startswith(
        "Local (on this PC): small is no longer offered, your choice is now "
        "large-v3-turbo."
    )


def test_a_retired_local_model_under_a_remote_engine_moves_without_a_notice(tmp_path):
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "groq",
            "model_size": "medium",
        },
    )
    store = SettingsStore(path)

    assert store.load().model_size == "large-v3-turbo"
    assert store.load().pending_model_moves == []


def test_a_local_and_a_remote_retirement_share_one_notice(tmp_path):
    """Both lines reach the one tray notice, so neither swallows the other:
    the remote engine counts because its key is stored."""
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "model_size": "base",
            "openai_model": "whisper-1",
            "has_openai_key": True,
        },
    )
    store = SettingsStore(path)
    store.load()

    lines = _notice(store).split("\n")
    assert len(lines) == 2
    assert lines[0].startswith("Local (on this PC): base is no longer offered")
    assert "large-v3-turbo" in lines[0]
    assert lines[1].startswith("OpenAI: whisper-1 is no longer offered")


def test_a_model_that_is_only_not_downloaded_is_never_replaced(tmp_path):
    """The selected local model is strict: nothing here looks at the disk, and
    an offered model stays selected, downloaded or not."""
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "model_size": "fluid-speech-pro",
            "model_dir": str(tmp_path / "an-empty-model-dir"),
        },
    )
    store = SettingsStore(path)

    assert store.load().model_size == "fluid-speech-pro"
    assert store.load().pending_model_moves == []


def test_the_new_models_are_classified_for_the_streaming_filter():
    """The Transcription tab hides models that cannot stream while Streaming is
    selected; it asks `supports_streaming`. Of the local models only Nemotron
    streams since the Whisper rolling window was removed (2026-12-07)."""
    from stt_app.config import (
        FASTER_WHISPER_MODEL_SIZES,
        NEMOTRON_MODEL_SIZE,
        VALID_MODEL_SIZES,
        supports_streaming,
    )

    for model in ("fluid-speech-pro", "granite-speech-5.0-2b"):
        assert supports_streaming("local", model) is False
    for model in FASTER_WHISPER_MODEL_SIZES:
        assert supports_streaming("local", model) is False
    assert [m for m in VALID_MODEL_SIZES if supports_streaming("local", m)] == [
        NEMOTRON_MODEL_SIZE
    ]
    # The engine picker asks without a model: local still streams (Nemotron).
    assert supports_streaming("local") is True


def _whisper_streaming_store(tmp_path, **fields):
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "mode": "streaming",
            "model_size": "large-v3",
            **fields,
        },
    )
    return SettingsStore(path)


def test_a_saved_whisper_streaming_choice_moves_once_to_batch(tmp_path):
    """Whisper no longer streams: the saved Streaming mode becomes Batch, the
    model stays, and the tray says what happened, why and what does stream."""
    from stt_app.config import streaming_engines_phrase

    store = _whisper_streaming_store(tmp_path)

    settings = store.load()
    assert settings.mode == "batch"
    assert settings.model_size == "large-v3"
    assert json.loads(store.path.read_text(encoding="utf-8"))["mode"] == "batch"
    notice = _notice(store)
    assert "Whisper" in notice
    assert "Batch" in notice
    assert "word errors" in notice
    assert streaming_engines_phrase() in notice
    assert "no longer offered" not in notice

    # Once: after the tray showed it, a later start finds nothing to say.
    store.clear_model_notice(settings.pending_model_moves)
    again = SettingsStore(store.path)
    assert again.load().mode == "batch"
    assert again.load().pending_model_moves == []


def test_the_whisper_streaming_notice_fits_one_balloon(tmp_path):
    from stt_app.config import TRAY_MESSAGE_MAX_CHARS

    notices = _notices(_whisper_streaming_store(tmp_path))

    assert len(notices) == 1
    assert len(notices[0][0]) <= TRAY_MESSAGE_MAX_CHARS


@pytest.mark.parametrize(
    "fields",
    [
        {"model_size": "nemotron-3.5-asr-streaming-0.6b-int4"},
        # Batch-only already; the Transcription tab flags it, nothing moves.
        {"model_size": "parakeet-tdt-0.6b-v3"},
        # A remote engine never reads `model_size`.
        {"engine": "deepgram"},
        {"engine": "groq"},
        {"mode": "batch"},
    ],
    ids=["nemotron", "batch-only model", "deepgram", "groq", "already batch"],
)
def test_only_a_local_whisper_streaming_choice_changes_mode(tmp_path, fields):
    store = _whisper_streaming_store(tmp_path, **fields)

    settings = store.load()

    expected = fields.get("mode", "streaming")
    assert settings.mode == expected
    assert settings.pending_model_moves == []


def test_a_retired_whisper_streaming_choice_gets_both_lines(tmp_path):
    """`tiny` moves to `large-v3-turbo`, which does not stream: the model line
    and then the mode line. Together they exceed one tray balloon, so each is
    shown in its own, and each must fit the tray's limit on its own."""
    from stt_app.config import TRAY_MESSAGE_MAX_CHARS

    store = _whisper_streaming_store(tmp_path, model_size="tiny")

    settings = store.load()

    assert settings.model_size == "large-v3-turbo"
    assert settings.mode == "batch"
    balloons = [text for text, _moves in _notices(store)]
    assert len(balloons) == 2, balloons
    assert balloons[0].startswith("Local (on this PC): tiny is no longer offered")
    assert "Batch" in balloons[1]
    for text in balloons:
        assert len(text) <= TRAY_MESSAGE_MAX_CHARS, (len(text), text)


@pytest.mark.parametrize(("local_model", "local_moves"), [("large-v3", 0), ("tiny", 1)])
def test_a_retired_cloud_model_and_a_whisper_streaming_choice_share_one_notice_list(
    tmp_path, local_model, local_moves
):
    """Both kinds of move wait in the one pending list: the local model move
    (if any), then the cloud model move (found without regard to case or
    blanks), then the mode move. Every line reaches a balloon within the
    tray's limit, and one clear empties the list."""
    from stt_app.config import TRAY_MESSAGE_MAX_CHARS

    store = _whisper_streaming_store(
        tmp_path,
        model_size=local_model,
        openai_model="  Whisper-1 ",
        has_openai_key=True,
    )

    settings = store.load()

    assert settings.model_size == ("large-v3-turbo" if local_moves else local_model)
    assert settings.mode == "batch"
    assert settings.openai_model == "gpt-transcribe"
    moves = settings.pending_model_moves
    assert [(m["engine"], m.get("kind", "model")) for m in moves] == [
        *[("local", "model")] * local_moves,
        ("openai", "model"),
        ("local", "mode"),
    ]
    assert moves[local_moves]["from"] == "Whisper-1"
    notices = _notices(store)
    shown = [move for _text, balloon in notices for move in balloon]
    assert shown == moves
    text = " ".join(balloon for balloon, _moves in notices)
    assert "OpenAI: Whisper-1 is no longer offered" in text
    assert "Batch" in text
    for balloon, _moves in notices:
        assert len(balloon) <= TRAY_MESSAGE_MAX_CHARS, (len(balloon), balloon)

    store.clear_model_notice(moves)
    assert SettingsStore(store.path).load().pending_model_moves == []


@pytest.mark.parametrize("language", ["auto", "de", "en"])
def test_a_saved_distil_large_v3_5_moves_once_to_large_v3_turbo(tmp_path, language):
    """distil-large-v3.5 was retired on 2026-12-08 (English only, and neither
    more accurate nor faster than large-v3-turbo, which also covers German).
    Its saved choice moves like any other, whatever language was set: the
    English-only restriction left with it, so German stays German."""
    store = _local_retirement_store(
        tmp_path, model_size="distil-large-v3.5", language_mode=language
    )

    settings = store.load()

    assert settings.model_size == "large-v3-turbo"
    assert settings.language_mode == language
    assert settings.mode == "batch"
    notice = _notice(store)
    assert notice.startswith(
        "Local (on this PC): distil-large-v3.5 is no longer offered, "
        "your choice is now large-v3-turbo."
    )
    assert "Downloading it now (~1.62 GB)" in notice
    store.clear_model_notice(settings.pending_model_moves)
    assert SettingsStore(store.path).load().pending_model_moves == []


def test_a_retired_distil_streaming_choice_gets_both_lines(tmp_path):
    """distil-large-v3.5 + Streaming: the model line, then the Batch line,
    each in a balloon within the tray's limit."""
    from stt_app.config import TRAY_MESSAGE_MAX_CHARS

    store = _whisper_streaming_store(tmp_path, model_size="distil-large-v3.5")

    settings = store.load()

    assert (settings.model_size, settings.mode) == ("large-v3-turbo", "batch")
    balloons = [text for text, _moves in _notices(store)]
    assert len(balloons) == 2, balloons
    assert balloons[0].startswith(
        "Local (on this PC): distil-large-v3.5 is no longer offered"
    )
    assert "Batch" in balloons[1]
    for text in balloons:
        assert len(text) <= TRAY_MESSAGE_MAX_CHARS, (len(text), text)


def test_a_retirement_lands_a_streaming_choice_on_a_model_that_streams_or_on_batch(
    tmp_path,
):
    """A retired Whisper size (which streamed once) lands on a Whisper size,
    which does not: its saved Streaming mode moves to Batch with the notice.
    The other retired models were batch-only like their successors, so their
    saved mode is left as it was and the Transcription tab flags it."""
    from stt_app.config import (
        FASTER_WHISPER_MODEL_SIZES,
        RETIRED_LOCAL_MODEL_SUCCESSORS,
        supports_streaming,
    )

    for index, (old, new) in enumerate(sorted(RETIRED_LOCAL_MODEL_SUCCESSORS.items())):
        folder = tmp_path / str(index)
        folder.mkdir()
        settings = _whisper_streaming_store(folder, model_size=old).load()
        assert settings.model_size == new
        if new in FASTER_WHISPER_MODEL_SIZES:
            assert settings.mode == "batch", old
        else:
            assert supports_streaming("local", new) is False, old
            assert settings.mode == "streaming", old


def test_a_pending_mode_move_is_stored_as_a_marked_move(tmp_path):
    """The mode move waits in the same pending list as the model moves, so a
    start closed before the tray showed it announces it at the next one; its
    `kind` tells the notice it is not a model."""
    store = _whisper_streaming_store(tmp_path)
    store.load()
    stored = json.loads(store.path.read_text(encoding="utf-8"))["pending_model_moves"]

    assert stored == [
        {
            "engine": "local",
            "from": "streaming",
            "to": "batch",
            "extra": "",
            "kind": "mode",
        }
    ]


def test_a_pending_move_to_a_model_retired_since_lands_on_its_final_successor(
    tmp_path,
):
    """An unannounced `tiny -> small` from a build before `small` was retired
    must not name `small` ("your choice is now small. Downloading it now",
    while nothing downloads): it becomes one move to the final successor, and
    showing it clears it."""
    path = _write_settings(
        tmp_path,
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "engine": "local",
            "model_size": "large-v3-turbo",
            "pending_model_moves": [
                {"engine": "local", "from": "tiny", "to": "small", "extra": ""}
            ],
        },
    )
    store = SettingsStore(path)

    moves = store.load().pending_model_moves
    notice = _notice(store)

    assert moves == [
        {"engine": "local", "from": "tiny", "to": "large-v3-turbo", "extra": ""}
    ]
    assert "small" not in notice.lower(), notice
    store.clear_model_notice(moves)
    assert store.load().pending_model_moves == []


@pytest.mark.parametrize("primary", ["missing", "damaged", "empty"])
def test_a_save_keeps_pending_moves_that_only_the_backup_holds(tmp_path, primary):
    path = tmp_path / "settings.json"
    good = AppSettings().to_dict()
    good["pending_model_moves"] = [
        {"engine": "local", "from": "tiny", "to": "large-v3-turbo", "extra": ""}
    ]
    backup_path(path).write_text(json.dumps(good), encoding="utf-8")
    if primary == "damaged":
        path.write_text("{nope", encoding="utf-8")

    if primary == "empty":
        path.write_text("{}", encoding="utf-8")

    SettingsStore(path).save(AppSettings())

    assert [
        move["from"] for move in SettingsStore(path).load().pending_model_moves
    ] == ["tiny"]


@pytest.mark.parametrize("primary", ["missing", "damaged"])
def test_save_leaves_the_only_settings_copy_when_its_read_is_blocked(
    tmp_path, files_no_read_gets_past, primary
):
    path = tmp_path / "settings.json"
    backup = backup_path(path)
    original = json.dumps(AppSettings(language_mode="de").to_dict()).encode()
    backup.write_bytes(original)
    if primary == "damaged":
        path.write_text("{bad", encoding="utf-8")

    with files_no_read_gets_past(backup), pytest.raises(StoreUnavailableError):
        SettingsStore(path).save(AppSettings())

    assert backup.read_bytes() == original
    if primary == "damaged":
        assert path.read_text(encoding="utf-8") == "{bad"
    else:
        assert not path.exists()
