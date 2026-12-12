import concurrent.futures
import io
import logging
import math
import struct
import threading
import time
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import (
    FailSubmitExecutor,
    FakeCapture,
    FakeHotkeyManager,
    FakeHotkeyManagerAllFail,
    FakeLastRecordingStore,
    FakeOverlay,
    FakeSettingsStore,
    FakeStreamingTranscriber,
    FakeTextInserter,
    FakeWindowFocusHelper,
    ImmediateExecutor,
    make_controller,
)
from PySide6 import QtWidgets

import stt_app.controller as controller_module
from stt_app import clipboard_copy
from stt_app.config import (
    ASSEMBLYAI_STT_3_7_LANGUAGE_MODES,
    CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
    CONCURRENT_TRANSCRIPTION_MODE_INSERT,
    DEEPGRAM_NOVA_3_LANGUAGE_MODES,
    DEFAULT_ENGINE,
    DEFAULT_HOTKEY,
    ENGINE_LANGUAGE_MODES,
    FALLBACK_HOTKEY,
    OVERLAY_ERROR_ACTION_INSERT,
    SPEECHMATICS_LANGUAGE_MODES,
    VALID_ENGINES,
    streaming_engines_phrase,
)
from stt_app.controller import DictationController
from stt_app.last_recording_store import LastRecordingStore
from stt_app.persistence import backup_path
from stt_app.settings_store import (
    AppSettings,
    SettingsStore,
    apply_engine_model_selection,
)
from stt_app.text_inserter import TextInserter, TextInsertionError
from stt_app.transcript_history import TranscriptHistoryStore


class DeferredExecutor:
    def __init__(self):
        self.calls = []

    def submit(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))
        return

    def shutdown(self, wait=False, cancel_futures=False):
        pass


def test_controller_falls_back_to_safe_hotkey():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=DEFAULT_HOTKEY, keep_transcript_in_clipboard=False)
    store = FakeSettingsStore(settings)
    hotkey_manager = FakeHotkeyManager()
    overlay = FakeOverlay()

    controller = DictationController(
        settings_store=store,
        hotkey_manager=hotkey_manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    controller.reload_settings(re_register_hotkey=True)
    controller.show_idle_status()

    assert hotkey_manager.calls[0] == DEFAULT_HOTKEY
    assert hotkey_manager.calls[1] == FALLBACK_HOTKEY

    # The user's choice must survive. Another program holding the hotkey is
    # temporary; persisting the fallback made it permanent, so once that
    # program closed the app had already forgotten what the user wanted.
    assert controller.settings.hotkey == DEFAULT_HOTKEY
    assert store.saved is None or store.saved.hotkey == DEFAULT_HOTKEY
    assert controller._active_hotkey == FALLBACK_HOTKEY
    assert any("used by another program" in detail for _s, detail in overlay.states)
    # The idle line must name the key that actually works, not the stored one.
    assert any(f"Hotkey: {FALLBACK_HOTKEY}" in detail for _s, detail in overlay.states)

    controller.shutdown()
    _ = app


def test_controller_shows_error_when_all_hotkey_registration_fails():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=DEFAULT_HOTKEY, keep_transcript_in_clipboard=False)
    store = FakeSettingsStore(settings)
    hotkey_manager = FakeHotkeyManagerAllFail()
    overlay = FakeOverlay()

    controller = DictationController(
        settings_store=store,
        hotkey_manager=hotkey_manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    controller.reload_settings(re_register_hotkey=True)
    controller.show_idle_status()

    assert overlay.states
    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "in use by other programs" in detail

    controller.shutdown()
    _ = app


def test_controller_restores_target_focus_before_insert():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    store = FakeSettingsStore(settings)
    hotkey_manager = FakeHotkeyManager()
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()

    controller = DictationController(
        settings_store=store,
        hotkey_manager=hotkey_manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )

    controller._target_window_handle = 555
    controller._on_transcription_ready("hello world")

    assert focus_helper.restore_calls == [555]
    assert inserter.calls == [("hello world", 555, settings.paste_mode)]
    assert inserter.expected_foregrounds == [555]

    controller.shutdown()
    _ = app


def test_controller_sends_the_top_level_target_and_the_focused_paste_child():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    inserter = FakeTextInserter()
    focus = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(paste_mode="auto")),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus,
    )
    try:
        assert controller._insert_text_at_target(
            "hello", restore_focus=True, target_handle=focus.captured
        )
        assert inserter.calls == [("hello", focus.captured_caret, "auto")]
        assert inserter.expected_foregrounds == [focus.captured]
    finally:
        controller.shutdown()
    _ = app


def test_consecutive_transcripts_in_same_control_do_not_receive_separator():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    inserter = FakeTextInserter()
    focus = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings()),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus,
    )
    signature = focus.capture_target_signature()

    assert controller._insert_text_at_target(
        "first transcript",
        restore_focus=False,
        target_handle=focus.captured,
        target_signature=signature,
    )
    assert controller._insert_text_at_target(
        "second transcript",
        restore_focus=False,
        target_handle=focus.captured,
        target_signature=signature,
    )

    assert [call[0] for call in inserter.calls] == [
        "first transcript",
        "second transcript",
    ]
    controller.shutdown()
    _ = app


def test_separate_transcript_pastes_never_depend_on_target_control():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    inserter = FakeTextInserter()
    focus = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings()),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus,
    )

    assert controller._insert_text_at_target(
        "first",
        restore_focus=False,
        target_handle=100,
        target_signature=(100, 101, 102),
    )
    assert controller._insert_text_at_target(
        "second",
        restore_focus=False,
        target_handle=100,
        target_signature=(100, 101, 103),
    )

    assert [call[0] for call in inserter.calls] == ["first", "second"]
    controller.shutdown()
    _ = app


def test_controller_does_not_paste_when_target_focus_restore_fails(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    focus_helper.restore_target_window = lambda _hwnd: False
    clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._target_window_handle = 555

    controller._on_transcription_ready("sensitive transcript")

    assert inserter.calls == []
    assert clipboard.text() == "sensitive transcript"
    assert overlay.states[-1][0] == "Error"
    assert "could not be restored" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


class FakeClipboard:
    def __init__(self):
        self.value = ""

    def setText(self, text):
        self.value = text

    def text(self):
        return self.value


def test_controller_copies_transcript_on_insert_error(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    store = FakeSettingsStore(settings)
    hotkey_manager = FakeHotkeyManager()
    overlay = FakeOverlay()
    inserter = FakeTextInserter(should_fail=True)
    focus_helper = FakeWindowFocusHelper()

    controller = DictationController(
        settings_store=store,
        hotkey_manager=hotkey_manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._target_window_handle = 555
    controller._on_transcription_ready("copy me")

    assert fake_clipboard.text() == "copy me"
    assert overlay.states[-1][0] == "Error"
    assert "Transcript copied to clipboard." in overlay.states[-1][1]

    controller.shutdown()
    _ = app


def test_controller_preserves_clipboard_on_contention_error(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    overlay = FakeOverlay()

    class ContendedInserter:
        def insert_text_with_options(
            self,
            text,
            target_hwnd=None,
            paste_mode="auto",
            restore_clipboard=True,
            **_kwargs,
        ):
            raise TextInsertionError(
                "Clipboard changed during paste.",
                allow_clipboard_fallback=False,
            )

    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=ContendedInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    fake_clipboard = FakeClipboard()
    fake_clipboard.setText("user copy")
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._target_window_handle = 555
    controller._on_transcription_ready("do not overwrite")

    assert fake_clipboard.text() == "user copy"
    assert overlay.states[-1][0] == "Error"
    assert "current clipboard left untouched" in overlay.states[-1][1]

    controller.shutdown()
    _ = app


def test_failed_insert_shows_the_transcript_and_copies_only_it(monkeypatch):
    """The transcript must be readable while the insertion error is shown."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    overlay = FakeOverlay()

    class FailingInserter:
        def insert_text_with_options(
            self,
            text,
            target_hwnd=None,
            paste_mode="auto",
            restore_clipboard=True,
            **_kwargs,
        ):
            raise TextInsertionError("Target window did not accept the paste.")

    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FailingInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    monkeypatch.setattr(clipboard_copy, "_writer", FakeClipboard().setText)

    controller._target_window_handle = 555
    controller._on_transcription_ready("the transcribed sentence")

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Target window did not accept the paste." in detail
    assert "the transcribed sentence" in detail
    # Copy must yield the transcript, not the error message around it.
    assert overlay.state_kwargs[-1]["copy_text"] == "the transcribed sentence"
    # Retry would re-transcribe; the transcription succeeded, so the overlay
    # must offer inserting the transcript again instead.
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

    controller.shutdown()
    _ = app


def test_controller_records_history_when_insert_fails(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(should_fail=True),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
        history_store=history_store,
    )
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._last_transcribe_settings = settings
    controller._target_window_handle = 987
    controller._on_transcription_ready("saved despite paste failure")

    entries = history_store.load()
    assert [entry.text for entry in entries] == ["saved despite paste failure"]
    assert entries[0].model == settings.model_size
    assert controller._last_transcribe_settings is None

    controller.shutdown()
    _ = app


def test_controller_history_uses_transcription_settings_snapshot(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    current_settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        model_size="large-v3-turbo",
        keep_transcript_in_clipboard=False,
    )
    transcribe_settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        model_size="large-v3",
        keep_transcript_in_clipboard=False,
    )
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    controller = DictationController(
        settings_store=FakeSettingsStore(current_settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
        history_store=history_store,
    )

    controller._last_transcribe_settings = transcribe_settings
    controller._on_transcription_ready("model snapshot")

    entries = history_store.load()
    assert entries[0].model == "large-v3"

    controller.shutdown()
    _ = app


def test_stream_finalize_keeps_settings_snapshot_for_queued_result(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    current_settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="large-v3-turbo",
        keep_transcript_in_clipboard=False,
    )
    stream_settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="nemotron-3.5-asr-streaming-0.6b-int4",
        keep_transcript_in_clipboard=False,
    )
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    last_recording_store = FakeLastRecordingStore()
    controller = DictationController(
        settings_store=FakeSettingsStore(current_settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
        history_store=history_store,
        last_recording_store=last_recording_store,
    )
    controller._executor = DeferredExecutor()
    controller._active_session_mode = "streaming"
    controller._active_stream_settings = stream_settings
    last_recording_store.save_recording(b"wav", keep_after_success=False)

    controller._submit_stream_finalize()
    request_token = controller._active_request_token
    controller._active_stream_settings = None
    controller._on_transcription_ready(
        "stream settings snapshot", request_token=request_token
    )

    entries = history_store.load()
    assert entries[0].model == "nemotron-3.5-asr-streaming-0.6b-int4"
    assert last_recording_store.transcribing == [
        ("local", "nemotron-3.5-asr-streaming-0.6b-int4", "streaming")
    ]
    assert last_recording_store.transcribing_ids == ["rec-1"]

    controller.shutdown()
    _ = app


def test_controller_keeps_transcript_in_clipboard_on_success(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=True,
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._target_window_handle = 123
    controller._on_transcription_ready("persist me")

    assert fake_clipboard.text() == "persist me"
    assert controller._overlay.states[-1][0] == "Done"

    controller.shutdown()
    _ = app


def test_controller_reveals_overlay_briefly_after_successful_result():
    from stt_app.config import OVERLAY_RESULT_REVEAL_MS

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._target_window_handle = 123

    controller._on_transcription_ready("hello world")

    assert overlay.states[-1][0] == "Done"
    assert overlay.reveal_durations[-1:] == [OVERLAY_RESULT_REVEAL_MS]

    controller.shutdown()
    _ = app


def test_controller_reveals_overlay_longer_when_insertion_fails(monkeypatch):
    from stt_app.config import OVERLAY_ERROR_REVEAL_MS

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(should_fail=True),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._target_window_handle = 123
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._on_transcription_ready("insertion will fail")

    # Insertion failed -> overlay shows an error and is revealed for longer so
    # the transcript can still be copied from it.
    assert overlay.states[-1][0] == "Error"
    assert overlay.reveal_durations[-1:] == [OVERLAY_ERROR_REVEAL_MS]
    assert fake_clipboard.text() == "insertion will fail"

    controller.shutdown()
    _ = app


def test_copy_last_transcript_returns_false_when_empty(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    assert controller.copy_last_transcript_to_clipboard() is False

    controller._last_transcript = "latest text"
    assert controller.copy_last_transcript_to_clipboard() is True
    assert fake_clipboard.text() == "latest text"

    controller.shutdown()
    _ = app


def test_controller_edits_last_transcript_history_entry(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
        history_store=history_store,
    )
    monkeypatch.setattr(
        "stt_app.transcript_edit_dialog.TranscriptEditDialog.get_text",
        lambda _parent, _text: "corrected text",
    )

    controller._target_window_handle = 987
    controller._on_transcription_ready("original text")
    edited = controller.edit_last_transcript()

    assert edited is True
    assert controller._last_transcript == "corrected text"
    assert [entry.text for entry in history_store.load()] == ["corrected text"]
    assert overlay.states[-1] == ("Done", "corrected text")
    controller.shutdown()
    _ = app


def test_background_and_import_history_do_not_replace_edit_target(
    monkeypatch,
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
    )
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
        history_store=history_store,
    )
    controller._target_window_handle = 987
    controller._on_transcription_ready("foreground transcript")
    foreground_entry = controller._last_history_entry
    assert foreground_entry is not None

    background_job = controller._register_transcription_job(77, settings, "batch")
    background_job.background_delivery = "history"
    controller._handle_background_transcription_ready(
        background_job,
        "background transcript",
    )

    class _FakeTranscriber:
        def transcribe_batch(self, _source):
            return "import transcript"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )
    audio_path = tmp_path / "external.wav"
    audio_path.write_bytes(b"RIFF")
    assert controller.transcribe_audio_file(str(audio_path)) == (
        True,
        "import transcript",
    )

    assert controller._last_transcript == "foreground transcript"
    assert controller._last_history_entry == foreground_entry
    monkeypatch.setattr(
        "stt_app.transcript_edit_dialog.TranscriptEditDialog.get_text",
        lambda _parent, _text: "corrected foreground",
    )
    assert controller.edit_last_transcript() is True
    history_entries = history_store.load()
    assert [entry.text for entry in history_entries] == [
        "corrected foreground",
        "background transcript",
        "import transcript",
    ]
    assert history_entries[-1].source_audio_path == str(audio_path.resolve())
    controller.shutdown()
    _ = app


def test_a_streaming_start_with_a_batch_only_engine_names_the_engines_that_stream():
    """The sentence listed "Local, AssemblyAI or Deepgram" by hand and left
    ElevenLabs out when it began to stream."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="groq", mode="streaming")
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    controller.start_recording()

    state, detail = overlay.states[-1][:2]
    assert state == "Error"
    assert "Streaming is not available for Groq" in detail
    assert f"pick {streaming_engines_phrase()}." in detail

    controller.shutdown()
    _ = app


def test_a_streaming_start_with_a_whisper_model_names_what_streams():
    """Whisper no longer streams; the sentence said "pick a Whisper or
    Nemotron model". The start-up move covers a saved choice; this is the
    guard behind it."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY, engine="local", model_size="large-v3", mode="streaming"
    )
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    controller.start_recording()

    state, detail = overlay.states[-1][:2]
    assert state == "Error"
    assert "Streaming is not available for the local model large-v3" in detail
    assert "Whisper" not in detail
    assert f"pick {streaming_engines_phrase()}." in detail

    controller.shutdown()
    _ = app


def test_controller_streaming_mode_uses_transcriber_streaming(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        # Explicit: the default local model is batch-only; streaming needs another.
        model_size="small",
        mode="streaming",
        keep_transcript_in_clipboard=False,
    )
    store = FakeSettingsStore(settings)
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    transcriber = FakeStreamingTranscriber()
    focus_helper = FakeWindowFocusHelper()
    FakeCapture.instances = []

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )

    controller = DictationController(
        settings_store=store,
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._executor = ImmediateExecutor()

    controller.start_recording()
    assert transcriber.started is True
    assert FakeCapture.instances
    capture = FakeCapture.instances[-1]
    assert capture.started is True

    capture.chunk_callback(b"\x00\x01")
    controller.stop_recording()

    assert transcriber.chunks == [b"\x00\x01"]
    assert transcriber.stopped is True
    assert inserter.calls == [
        ("stream final", focus_helper.captured_caret, settings.paste_mode),
    ]
    assert overlay.states[-1][0] == "Done"

    controller.shutdown()
    _ = app


def test_controller_prefers_caret_handle_for_insertion_target():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
    store = FakeSettingsStore(settings)
    hotkey_manager = FakeHotkeyManager()
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()

    controller = DictationController(
        settings_store=store,
        hotkey_manager=hotkey_manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )

    controller._target_window_handle = 555
    controller._target_focus_signature = (555, 556, 557)
    focus_helper.current, focus_helper.current_focus, focus_helper.current_caret = (
        555,
        556,
        557,
    )
    controller._on_transcription_ready("hello world")

    assert focus_helper.restore_calls == [555]
    assert inserter.calls == [("hello world", 557, settings.paste_mode)]

    controller.shutdown()
    _ = app


def test_controller_streaming_aborts_when_focus_changes(monkeypatch):
    """Pins the opt-in hard abort.

    The default no longer ends the session on a focus change -- it
    suspends insertion and delivers the rest at stop -- so this has to
    ask for the old behaviour explicitly.
    """
    monkeypatch.setattr("stt_app.controller.STREAMING_ABORT_ON_FOCUS_CHANGE", True)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        # Explicit: the default local model is batch-only; streaming needs another.
        model_size="small",
        mode="streaming",
        keep_transcript_in_clipboard=False,
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    focus_helper = FakeWindowFocusHelper()
    FakeCapture.instances = []

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )

    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._executor = ImmediateExecutor()

    beep_calls = {"count": 0}
    monkeypatch.setattr(
        controller,
        "_play_abort_beep",
        lambda: beep_calls.__setitem__("count", beep_calls["count"] + 1),
    )

    controller.start_recording()
    capture = FakeCapture.instances[-1]
    focus_helper.current = 123456  # simulate user focus switch away from target
    capture.chunk_callback(b"\x00\x01")

    assert transcriber.aborted is True
    assert transcriber.stopped is False
    assert capture.stopped is True
    assert controller._audio_capture is None
    assert beep_calls["count"] == 1
    assert overlay.states[-1][0] == "Error"
    assert "focus changed" in overlay.states[-1][1].lower()

    controller.shutdown()
    _ = app


def test_controller_streaming_aborts_when_focus_control_changes(monkeypatch):
    """Pins the opt-in hard abort.

    The default no longer ends the session on a focus change -- it
    suspends insertion and delivers the rest at stop -- so this has to
    ask for the old behaviour explicitly.
    """
    monkeypatch.setattr("stt_app.controller.STREAMING_ABORT_ON_FOCUS_CHANGE", True)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        # Explicit: the default local model is batch-only; streaming needs another.
        model_size="small",
        mode="streaming",
        keep_transcript_in_clipboard=False,
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    focus_helper = FakeWindowFocusHelper()
    FakeCapture.instances = []

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )

    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._executor = ImmediateExecutor()

    controller.start_recording()
    focus_helper.current = focus_helper.captured  # same top-level window
    focus_helper.current_focus = focus_helper.captured_focus
    focus_helper.current_caret = 999999  # changed caret owner
    controller._on_stream_focus_poll()

    assert transcriber.aborted is True
    assert controller._audio_capture is None
    assert overlay.states[-1][0] == "Error"
    assert "focus changed" in overlay.states[-1][1].lower()

    controller.shutdown()
    _ = app


def test_live_streaming_does_not_insert_into_a_new_child_during_clipboard_settle():
    focus = FakeWindowFocusHelper()

    class Clipboard:
        def __init__(self):
            self.text = "original clipboard"
            self.insertions = []

        def get_foreground_window(self):
            return focus.current

        def capture_clipboard_state(self):
            return self.text

        def get_clipboard_text(self):
            return self.text

        def set_clipboard_text(self, text, exclude_from_history=False):
            self.text = text

        def restore_clipboard_state(self, text):
            self.text = text

        def send_ctrl_v(self):
            self.insertions.append((focus.current_focus, self.text))

    change_focus = True

    def settle_clipboard(_delay):
        if change_focus:
            focus.current_focus = focus.current_caret = 999

    clipboard = Clipboard()
    inserter = TextInserter(
        backend=clipboard, sleep_fn=settle_clipboard, schedule_fn=lambda *_args: None
    )
    controller, _app = make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(paste_mode="send_input", keep_transcript_in_clipboard=False)
        ),
        text_inserter=inserter,
        window_focus_helper=focus,
    )
    controller._streaming_recording = True
    controller._audio_capture = FakeCapture()
    controller._target_window_handle = focus.captured
    controller._target_focus_signature = focus.capture_target_signature()

    try:
        controller._on_transcription_partial("hello world this is")
        controller._on_transcription_partial("hello world this is working now")

        assert clipboard.insertions == []
        assert clipboard.text == "original clipboard"
        assert controller._stream_committed_text == ""

        change_focus = False
        focus.current_focus = focus.captured_focus
        focus.current_caret = focus.captured_caret
        controller._on_transcription_partial("hello world this is working now today")

        assert clipboard.insertions == [(focus.captured_focus, "hello world this is")]
        assert controller._stream_committed_text == "hello world this is"
    finally:
        controller.shutdown()


def test_streaming_partial_insertions_continue_after_revisions():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A streaming-capable model explicitly. These tests call the partial
        # handlers directly, so they never reach the controller's refusal --
        # but a settings object describing a combination the app rejects is
        # not what any of them means to set up.
        model_size="small",
        keep_transcript_in_clipboard=False,
    )
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._streaming_recording = True
    controller._audio_capture = object()
    controller._target_window_handle = focus_helper.captured
    controller._target_focus_signature = focus_helper.capture_target_signature()

    partials = [
        "hello world",
        "hello world this",
        "hello there this is",
        "hello there this is working",
        "hello there this is working now",
    ]
    for partial in partials:
        controller._on_transcription_partial(partial)

    assert [call for call in inserter.calls if call[0] == "replace"] == []
    assert inserter.calls == [
        ("hello there", focus_helper.captured_caret, settings.paste_mode),
        (" this", focus_helper.captured_caret, settings.paste_mode),
    ]
    assert overlay.states[-1][0] == "Listening"
    assert controller._stream_committed_text == "hello there this"
    assert controller._stream_live_text == "hello there this is working now"

    controller.shutdown()
    _ = app


def test_streaming_partial_revision_can_shrink_live_tail():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A streaming-capable model explicitly. These tests call the partial
        # handlers directly, so they never reach the controller's refusal --
        # but a settings object describing a combination the app rejects is
        # not what any of them means to set up.
        model_size="small",
        keep_transcript_in_clipboard=False,
    )
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._streaming_recording = True
    controller._audio_capture = object()
    controller._target_window_handle = focus_helper.captured
    controller._target_focus_signature = focus_helper.capture_target_signature()

    controller._on_transcription_partial("hello world this")
    controller._on_transcription_partial("hello world")

    assert inserter.calls == []
    assert controller._stream_live_text == "hello world"

    controller.shutdown()
    _ = app


def test_streaming_insertion_handles_a_retracted_whole_session_partial():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        engine="soniox",
        keep_transcript_in_clipboard=False,
    )
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._streaming_recording = True
    controller._active_session_mode = "streaming"
    controller._audio_capture = object()
    controller._target_window_handle = focus_helper.captured
    controller._target_focus_signature = focus_helper.capture_target_signature()

    try:
        controller._on_transcription_partial("we should not ship this we should")
        controller._on_transcription_partial("we should")

        assert inserter.calls == []
        assert controller._overlay.states[-1] == ("Listening", "Live: we should")

        controller._audio_capture = None
        final_text = "we should proceed today"
        controller._on_transcription_ready(final_text)
        assert inserter.calls == [
            (final_text, focus_helper.captured_caret, settings.paste_mode)
        ]
        assert controller._overlay.states[-1] == ("Done", final_text)
    finally:
        controller._audio_capture = None
        controller.shutdown()
    _ = app


def test_streaming_finalize_appends_without_copying_revision(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
    )
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    focus = FakeWindowFocusHelper()
    focus.current, focus.current_focus, focus.current_caret = 555, 556, 557
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus,
    )
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._active_session_mode = "streaming"
    controller._stream_committed_text = "hello"
    controller._stream_live_text = "hello world now"
    controller._stream_last_partial_text = "hello world now"
    controller._target_window_handle = 555
    controller._target_focus_signature = (555, 556, 557)
    controller._on_transcription_ready("hello there now")

    assert fake_clipboard.text() == ""
    assert [call for call in inserter.calls if call[0] == "replace"] == []
    assert inserter.calls[-1] == (" there now", 557, settings.paste_mode)
    assert overlay.states[-1][0] == "Done"

    controller.shutdown()
    _ = app


def test_streaming_finalize_never_removes_live_tail(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
    )
    inserter = FakeTextInserter()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._active_session_mode = "streaming"
    controller._stream_committed_text = "hello world"
    controller._stream_live_text = "hello world extra"
    controller._stream_last_partial_text = "hello world extra"
    controller._target_window_handle = 555
    controller._target_focus_signature = (555, 556, 557)
    controller._on_transcription_ready("hello world")

    assert fake_clipboard.text() == ""
    assert inserter.calls == []

    controller.shutdown()
    _ = app


def test_streaming_finalize_inserts_final_text_when_live_insertion_disabled(
    monkeypatch,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(controller_module, "STREAMING_LIVE_INSERT_ENABLED", False)
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
    )
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    controller._active_session_mode = "streaming"
    controller._target_window_handle = focus_helper.captured
    controller._target_focus_signature = focus_helper.capture_target_signature()
    controller._on_transcription_partial("ignored live text")
    controller._on_transcription_ready("final transcript")

    assert fake_clipboard.text() == ""
    assert inserter.calls[-1] == (
        "final transcript",
        focus_helper.captured_caret,
        settings.paste_mode,
    )

    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# Model preloading tests
# ---------------------------------------------------------------------------


def test_controller_initialize_triggers_preload_for_local_engine():
    """When engine is local, initialize() should submit preload worker."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="local", hotkey=FALLBACK_HOTKEY)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._executor = ImmediateExecutor()
    controller._preload_executor = ImmediateExecutor()

    # Mock out the preload worker to verify it gets called.
    preload_called = []

    def mock_preload(_settings, generation, _key):
        preload_called.append(True)
        # Emit success signal directly.
        controller.model_preload_done.emit(generation, True, "Model loaded: small")

    controller._preload_model_worker = mock_preload
    controller.initialize()

    assert len(preload_called) == 1
    controller.shutdown()
    _ = app


def test_controller_initialize_skips_preload_for_remote_engine():
    """When engine is remote (e.g. assemblyai), no preload should happen."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="assemblyai", hotkey=FALLBACK_HOTKEY)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()

    preload_called = []
    controller._preload_model_worker = lambda *_args: preload_called.append(True)
    controller.initialize()

    assert len(preload_called) == 0
    # Should show idle (or error from hotkey) but not "Loading model..."
    assert any(s[0] in ("Idle", "Error") for s in overlay.states)
    controller.shutdown()
    _ = app


def test_controller_initialize_skips_preload_for_webgpu_local_model():
    """Without keep-loaded there is nothing to keep, so nothing is preloaded."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=False,
    )
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()

    preload_called = []
    controller._preload_model_worker = lambda *_args: preload_called.append(True)
    controller.initialize()

    assert preload_called == []
    assert any(state == "Idle" for state, _detail in overlay.states)
    controller.shutdown()
    _ = app


def test_controller_initialize_preloads_nemotron_for_prompt_streaming_start():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="nemotron-3.5-asr-streaming-0.6b-int4",
        hotkey=FALLBACK_HOTKEY,
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()

    preload_called = []
    controller._preload_model_worker = lambda *_args: preload_called.append(True)
    controller.initialize()

    assert preload_called == [True]
    controller.shutdown()
    _ = app


def test_controller_initialize_preloads_webgpu_when_keep_loaded_enabled():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=True,
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()

    preload_called = []
    controller._preload_model_worker = lambda *_args: preload_called.append(True)
    controller.initialize()

    assert preload_called == [True]
    controller.shutdown()
    _ = app


def test_controller_initialize_local_uses_preload_executor_only():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="local", hotkey=FALLBACK_HOTKEY)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._executor = FailSubmitExecutor()
    controller._preload_executor = ImmediateExecutor()

    preload_called = []

    def mock_preload(_settings, generation, _key):
        preload_called.append(True)
        controller.model_preload_done.emit(generation, True, "Model loaded: small")

    controller._preload_model_worker = mock_preload
    controller.initialize()

    assert preload_called == [True]
    controller.shutdown()
    _ = app


class _RefusingExecutor:
    """`Executor.submit` after `shutdown()`, or when no thread can start."""

    def __init__(self, failure=RuntimeError):
        self._failure = failure

    def submit(self, fn, *args, **kwargs):
        raise self._failure("cannot schedule new futures after shutdown")

    def shutdown(self, wait=False, cancel_futures=False):
        pass


@pytest.mark.parametrize("failure", [RuntimeError, MemoryError])
def test_a_preload_worker_that_cannot_be_scheduled_is_reported(failure):
    """The result slot and the overlay both said "loading" before the submit;
    with nothing to complete the generation they said so for good. A thread
    that cannot be allocated raises `MemoryError` as well as `RuntimeError`."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local", model_size="large-v3", hotkey=FALLBACK_HOTKEY
    )
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = _RefusingExecutor(failure)

    controller.initialize()

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "could not be started" in detail
    assert controller._current_preload_phase() == ""
    assert controller._preload_target_model is None
    failure = controller._model_preload_failure(controller.settings)
    assert failure is not None and "could not be started" in failure
    # The next save retries the preload instead of trusting the recorded slot.
    assert controller._local_model_preload_needed(controller.settings) is True
    controller.shutdown()
    _ = app


def test_a_preload_that_cannot_be_scheduled_is_retried_by_the_next_save():
    """The failure arm left `_preload_future` pointing at the previous
    generation's worker. `_matching_model_preload_running` paired that stale
    future with the new target key and answered True, so the save the user
    made to fix the problem found nothing to retry until the old worker
    finished -- and `_preload_owns_overlay` kept the idle line away too."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local", model_size="large-v3", hotkey=FALLBACK_HOTKEY
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    class _StillRunning:
        def done(self):
            return False

        def cancel(self):
            return False

    controller._preload_future = _StillRunning()
    controller._preload_executor = _RefusingExecutor()

    controller._start_local_model_preload()

    assert controller._preload_future is None
    assert controller._matching_model_preload_running(controller.settings) is False
    assert controller._local_model_preload_needed(controller.settings) is True
    assert controller._preload_owns_overlay() is False
    controller.shutdown()
    _ = app


def test_controller_preload_failure_is_reported_without_fallback():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local", model_size="large-v3", hotkey=FALLBACK_HOTKEY
    )
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    # Test the on_model_preload_done handler directly.
    controller._hotkey_registration_ok = (
        True  # Simulate successful hotkey registration.
    )
    controller._on_model_preload_done(0, True, "Model loaded: small")
    assert overlay.states[-1][0] != "Error"

    controller._on_model_preload_done(0, False, "No models found")
    assert overlay.states[-1][0] == "Error"

    controller.shutdown()
    _ = app


def test_keep_loaded_onnx_model_is_preloaded():
    """With keep-loaded on, the ONNX runtime is warmed like every other local
    model instead of being loaded again for each dictation."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=True,
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()
    preload_called: list[bool] = []
    controller._preload_model_worker = lambda *_args: preload_called.append(True)

    controller.initialize()

    assert preload_called == [True]
    controller.shutdown()
    _ = app


def test_webgpu_batch_transcriber_is_closed_after_worker(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=False,
    )

    class FakeWebGpuTranscriber:
        def __init__(self) -> None:
            self.closed = False

        def transcribe_batch(self, _audio_source):
            return "hello"

        def close(self):
            self.closed = True

    transcriber = FakeWebGpuTranscriber()
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    emitted = []
    controller.transcription_ready.connect(
        lambda token, text: emitted.append((token, text))
    )

    controller._transcribe_worker(7, b"RIFF", settings)

    assert emitted == [(7, "hello")]
    assert transcriber.closed is True
    assert controller._transcriber_cache is None
    controller.shutdown()
    _ = app


def test_webgpu_batch_transcriber_is_cached_when_keep_loaded(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=True,
    )

    class FakeWebGpuTranscriber:
        def __init__(self) -> None:
            self.closed = False
            self.calls = 0

        def transcribe_batch(self, _audio_source):
            self.calls += 1
            return "hello"

        def close(self):
            self.closed = True

    transcriber = FakeWebGpuTranscriber()
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    emitted = []
    controller.transcription_ready.connect(
        lambda token, text: emitted.append((token, text))
    )

    controller._transcribe_worker(7, b"RIFF", settings)

    assert emitted == [(7, "hello")]
    assert transcriber.closed is False
    assert controller._transcriber_cache is transcriber
    controller.shutdown()
    assert transcriber.closed is True
    _ = app


def test_preload_worker_failure_never_changes_selected_model(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local", model_size="large-v3", hotkey=FALLBACK_HOTKEY
    )
    store = FakeSettingsStore(settings)
    controller = DictationController(
        settings_store=store,
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    class DummyLocalTranscriber:
        def __init__(self, should_fail: bool) -> None:
            self.should_fail = should_fail

        def preload_model(self):
            if self.should_fail:
                raise RuntimeError("load failed")

    mediums = DummyLocalTranscriber(should_fail=True)
    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.LocalFasterWhisperTranscriber",
        DummyLocalTranscriber,
    )

    def fake_get_or_create(s: AppSettings):
        if s.model_size == "large-v3":
            return mediums
        raise AssertionError("unexpected model size")

    controller._get_or_create_transcriber = fake_get_or_create  # type: ignore[method-assign]
    emitted = []
    controller.model_preload_done.connect(
        lambda generation, ok, msg: emitted.append((generation, ok, msg))
    )

    key = controller._model_preload_key(settings)
    controller._preload_model_worker(settings, 1, key)

    assert emitted
    assert emitted[-1][1] is False
    assert "No fallback model was used" in emitted[-1][2]
    assert controller.settings.model_size == "large-v3"
    assert store.saved is None

    controller.shutdown()
    _ = app


def test_stale_preload_completion_does_not_override_active_progress():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    controller._preload_generation = 2
    controller._preload_target_model = "large-v3"

    controller._on_model_preload_done(1, False, "old model failed")

    assert controller._preload_target_model == "large-v3"
    assert controller._overlay.states == []
    controller.shutdown()
    _ = app


def test_preload_completion_does_not_overwrite_active_transcription_status():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_generation = 3
    controller._active_request_token = 42
    overlay.set_state("Processing", "Transcribing audio...")

    controller._on_model_preload_done(3, True, "Model loaded: small")

    assert overlay.states[-1] == ("Processing", "Transcribing audio...")
    controller.shutdown()
    _ = app


def test_matching_preload_failure_blocks_selected_model_transcription():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    settings = controller.settings
    key = controller._model_preload_key(settings)
    controller._record_model_preload_result(
        key,
        1,
        "Selected model 'small' could not be loaded. No fallback model was used.",
    )

    assert "No fallback model" in controller._model_preload_failure(settings)
    controller.shutdown()
    _ = app


def test_batch_worker_waits_for_matching_preload_before_runtime_acquisition():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="local", model_size="small", hotkey=FALLBACK_HOTKEY)
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    order = []

    class WaitingFuture:
        def done(self):
            return False

        def result(self, timeout=None):
            assert timeout == 0.1
            order.append("preload-finished")

    class Transcriber:
        def transcribe_batch(self, _wav_bytes):
            order.append("transcribed")
            return "selected model result"

    class Lease:
        transcriber = Transcriber()

        def release(self):
            order.append("released")

    key = controller._model_preload_key(settings)
    controller._preload_target_key = key
    controller._preload_future = WaitingFuture()

    def acquire(acquired_settings, *, allow_isolated=True):
        assert acquired_settings.model_size == "small"
        assert allow_isolated is True
        order.append("runtime-acquired")
        return Lease()

    controller._acquire_transcriber_runtime = acquire  # type: ignore[method-assign]
    emitted = []
    controller.transcription_ready.connect(
        lambda token, text: emitted.append((token, text))
    )

    controller._transcribe_worker(4, b"RIFF", settings)

    assert order == [
        "preload-finished",
        "runtime-acquired",
        "transcribed",
        "released",
    ]
    assert emitted == [(4, "selected model result")]
    controller.shutdown()
    _ = app


def test_batch_worker_cancels_while_waiting_without_acquiring_runtime():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="local", model_size="small", hotkey=FALLBACK_HOTKEY)
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    job = controller._register_transcription_job(6, settings, "batch")

    class CancelingFuture:
        def done(self):
            return False

        def result(self, timeout=None):
            assert timeout == 0.1
            job.aborting = True
            raise concurrent.futures.TimeoutError()

    key = controller._model_preload_key(settings)
    controller._preload_target_key = key
    controller._preload_future = CancelingFuture()
    controller._acquire_transcriber_runtime = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("a canceled wait must not acquire a runtime")
        )
    )
    canceled = []
    controller.transcription_canceled.connect(canceled.append)

    controller._transcribe_worker(6, b"RIFF", settings, job)

    assert canceled == [6]
    controller.shutdown()
    _ = app


def test_batch_worker_reports_preload_failure_without_creating_fallback():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="local", model_size="small", hotkey=FALLBACK_HOTKEY)
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    key = controller._model_preload_key(settings)
    failure = "Selected model 'small' could not be loaded. No fallback model was used."
    controller._record_model_preload_result(key, 1, failure)
    controller._acquire_transcriber_runtime = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("a failed selected model must not create a fallback")
        )
    )
    emitted = []
    controller.transcription_failed.connect(
        lambda token, message: emitted.append((token, message))
    )

    controller._transcribe_worker(5, b"RIFF", settings)

    assert emitted == [(5, failure)]
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# on_settings_changed tests
# ---------------------------------------------------------------------------


def test_on_settings_changed_preloads_for_local_engine():
    """on_settings_changed() should trigger preload when switching to local."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="local", hotkey=FALLBACK_HOTKEY)
    store = FakeSettingsStore(settings)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=store,
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()

    preload_called = []

    def mock_preload(_settings, generation, _key):
        preload_called.append(True)
        controller.model_preload_done.emit(generation, True, "Model loaded: small")

    controller._preload_model_worker = mock_preload
    controller.on_settings_changed()

    assert len(preload_called) == 1
    # Should have set "Processing" before preloading
    assert any(s[0] == "Processing" for s in overlay.states)
    controller.shutdown()
    _ = app


def test_settings_change_notice_keeps_running_settings_when_primary_is_unreadable():
    class _SettingsWithUnreadablePrimary(FakeSettingsStore):
        def load_for_edit(self):
            raise PermissionError("primary settings are locked")

    running = AppSettings(engine="groq", allow_insecure_key_storage=True)
    store = _SettingsWithUnreadablePrimary(running)
    hotkeys = FakeHotkeyManager()
    overlay = FakeOverlay()
    controller, app = make_controller(
        settings_store=store, hotkey_manager=hotkeys, overlay=overlay
    )
    store.save(AppSettings())

    controller.on_settings_changed()

    assert controller.settings == running
    assert hotkeys.calls == []
    assert overlay.always_on_top_values == []
    controller.shutdown()
    _ = app


def test_on_settings_changed_skips_preload_for_remote_engine():
    """on_settings_changed() should show idle for remote engines."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(engine="groq", hotkey=FALLBACK_HOTKEY)
    store = FakeSettingsStore(settings)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=store,
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()

    preload_called = []
    controller._preload_model_worker = lambda *_args: preload_called.append(True)
    controller.on_settings_changed()

    assert len(preload_called) == 0
    # Should show idle (or error from hotkey fallback) — NOT "Processing"
    last_state = overlay.states[-1][0]
    assert last_state in ("Idle", "Error")
    controller.shutdown()
    _ = app


def test_on_settings_changed_skips_preload_for_webgpu_local_model():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="granite-speech-5.0-2b",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=False,
    )
    store = FakeSettingsStore(settings)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=store,
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._preload_executor = ImmediateExecutor()

    preload_called = []
    controller._preload_model_worker = lambda *_args: preload_called.append(True)
    controller.on_settings_changed()

    assert preload_called == []
    assert any(state == "Idle" for state, _detail in overlay.states)
    controller.shutdown()
    _ = app


def test_idle_status_never_overwrites_an_active_recording():
    """A delayed preload timer must not report Idle while dictation runs.

    The overlay showing "Idle" made it look as if nothing was being recorded;
    pressing the hotkey again to "start" then stopped the running capture.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._hotkey_registration_ok = True
    controller._cancel_hotkey_registration_ok = True
    controller._show_overlay_hotkey_registration_ok = True
    controller._repaste_hotkey_registration_ok = True

    controller.show_idle_status()
    assert overlay.states[-1][0] == "Idle"

    # A recording started after the timer was armed.
    controller._audio_capture = object()
    overlay.set_state("Listening", "Speak now.")

    controller.show_idle_status()

    assert overlay.states[-1][0] == "Listening"
    controller._audio_capture = None
    controller.shutdown()
    _ = app


def test_overlay_language_change_keeps_the_loaded_model():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="small",
        language_mode="auto",
        hotkey=FALLBACK_HOTKEY,
    )
    store = FakeSettingsStore(settings)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=store,
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    preload_calls = []
    controller._start_local_model_preload = lambda: preload_calls.append(True)
    cached = object()
    controller._transcriber_cache = cached

    controller.set_language_mode("de")

    assert controller.settings.language_mode == "de"
    assert store.saved is not None
    assert store.saved.language_mode == "de"
    # The language is a per-request parameter, so switching it must neither
    # tear down the loaded runtime nor schedule a reload.
    assert controller._transcriber_cache is cached
    assert preload_calls == []
    assert overlay.language_options[-1][1] == "de"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("model", "stored_language", "runtime_language"),
    [
        ("small", "auto", "auto"),
        ("cohere-transcribe-2.0-nano", "ru", "auto"),
        ("cohere-transcribe-2.0", "ru", "auto"),
    ],
)
def test_language_change_reuses_the_cached_transcriber(
    monkeypatch, model, stored_language, runtime_language
):
    """A language switch must apply to the cached runtime, not rebuild it."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class FakeCachedTranscriber:
        def __init__(self, language_mode: str):
            self.language_mode = language_mode

        def set_language_mode(self, mode: str) -> None:
            self.language_mode = mode

    created: list[FakeCachedTranscriber] = []

    def fake_create(settings, secret_store=None):
        transcriber = FakeCachedTranscriber(settings.language_mode)
        created.append(transcriber)
        return transcriber

    monkeypatch.setattr(controller_module, "create_transcriber", fake_create)
    settings = AppSettings(
        engine="local",
        model_size=model,
        language_mode=stored_language,
        keep_onnx_model_loaded=True,
        hotkey=FALLBACK_HOTKEY,
    )
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller._start_local_model_preload = lambda: None

    first_lease = controller._acquire_transcriber_runtime(controller.settings)
    first = first_lease.transcriber
    first_lease.release()
    assert first.language_mode == runtime_language
    assert controller.settings.language_mode == stored_language
    controller.set_language_mode("de")
    second_lease = controller._acquire_transcriber_runtime(controller.settings)
    second = second_lease.transcriber
    second_lease.release()

    assert second is first
    assert len(created) == 1
    assert first.language_mode == "de"
    controller.shutdown()
    _ = app


def test_overlay_language_change_rejects_unsupported_cohere_auto():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        language_mode="de",
        hotkey=FALLBACK_HOTKEY,
    )
    store = FakeSettingsStore(settings)
    overlay = FakeOverlay()
    controller = DictationController(
        settings_store=store,
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )

    controller.set_language_mode("auto")

    assert controller.settings.language_mode == "de"
    assert store.saved is None
    assert overlay.language_options[-1] == (
        (
            "de",
            "en",
            "fr",
            "it",
            "es",
            "pt",
            "el",
            "nl",
            "pl",
            "ar",
            "vi",
            "zh",
            "ja",
            "ko",
        ),
        "de",
    )
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("engine", "model", "offered"),
    [
        ("deepgram", "nova-3", DEEPGRAM_NOVA_3_LANGUAGE_MODES),
        ("assemblyai", "assemblyai-stt-3-7", ASSEMBLYAI_STT_3_7_LANGUAGE_MODES),
        ("speechmatics", "enhanced", SPEECHMATICS_LANGUAGE_MODES),
    ],
)
def test_overlay_language_list_is_the_remote_models_own(engine, model, offered):
    """A remote engine keeps its model in its own field, `model_size` is the
    local one. The list used to be asked with `model_size`, so every remote
    model with a list of its own showed -- and `set_language_mode` accepted --
    the engine's default, wider one: Deepgram offered 118 languages for
    nova-3's 54, and Speechmatics Enhanced offered Auto, which only Melia 1 has."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = apply_engine_model_selection(
        AppSettings(engine=engine, language_mode="de", hotkey=FALLBACK_HOTKEY),
        engine,
        model,
    )
    store = FakeSettingsStore(settings)
    overlay = FakeOverlay()
    controller, _app = make_controller(settings_store=store, overlay=overlay)

    controller.reload_settings()

    assert overlay.language_options[-1] == (tuple(offered), "de")
    # What the engine's default list had over the model's own.
    refused = next(
        mode for mode in ENGINE_LANGUAGE_MODES[engine] if mode not in offered
    )
    controller.set_language_mode(refused)
    assert controller.settings.language_mode == "de"
    assert store.saved is None
    controller.set_language_mode("en")
    assert controller.settings.language_mode == "en"
    controller.shutdown()
    _ = app


def test_system_resume_closes_cached_webgpu_runtime():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=True,
    )
    controller, _app = make_controller(
        settings_store=FakeSettingsStore(settings),
        logger=logging.getLogger("test.controller"),
    )

    class CachedWebGpuTranscriber:
        model_size = "cohere-transcribe-03-2026"
        runtime_device = "webgpu"

        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    cached = CachedWebGpuTranscriber()
    controller._transcriber_cache = cached
    controller._transcriber_cache_key = controller._transcriber_identity(settings)

    controller.handle_system_resume()

    assert cached.closed is True
    assert controller._transcriber_cache is None
    assert controller._transcriber_cache_key is None
    controller.shutdown()
    _ = app


def test_system_resume_reads_the_onnx_model_from_the_cache_key_by_name():
    """The cache key alone must be able to trigger the resume teardown.

    A runtime that does not expose ``model_size`` leaves the key as the only
    evidence that an ONNX/WebGPU model is loaded. The key is read by name:
    ``model_size`` sits at index 1 today, so a positional read happens to
    agree -- which is exactly why the field order is pinned separately below.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        engine="local",
        model_size="cohere-transcribe-03-2026",
        hotkey=FALLBACK_HOTKEY,
        keep_onnx_model_loaded=True,
    )
    controller, _app = make_controller(
        settings_store=FakeSettingsStore(settings),
        logger=logging.getLogger("test.controller"),
    )

    class OpaqueRuntime:
        """No ``model_size``/``runtime_device`` attributes at all."""

        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    cached = OpaqueRuntime()
    controller._transcriber_cache = cached
    key = controller._transcriber_identity(settings)
    assert key.model_size == "cohere-transcribe-03-2026"

    controller._transcriber_cache_key = key

    controller.handle_system_resume()

    assert cached.closed is True
    assert controller._transcriber_cache is None
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# A settings save reloads the model only when the model actually changed
# ---------------------------------------------------------------------------


_RUNTIME_BASE_SETTINGS = AppSettings(
    engine="local",
    model_size="large-v3-turbo",
    hotkey=FALLBACK_HOTKEY,
    vad_enabled=False,
    silence_gate_enabled=True,
    silence_gate_threshold=0.004,
    custom_vocabulary="",
    local_onnx_device="auto",
    model_dir="",
    keep_onnx_model_loaded=True,
)


def _controller_with_loaded_model(settings):
    """Controller that already holds a preloaded runtime for ``settings``."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=FakeWindowFocusHelper(),
    )
    preloads: list[bool] = []
    controller._start_local_model_preload = lambda: preloads.append(True)
    closed: list[object] = []
    controller._close_cached_transcriber = closed.append
    cached = object()
    controller._transcriber_cache = cached
    controller._transcriber_cache_key = controller._transcriber_identity(settings)
    with controller._preload_result_lock:
        controller._preload_results[controller._model_preload_key(settings)] = (
            controller._preload_generation,
            None,
        )
    return controller, app, preloads, closed, cached


def _assert_reload_outcome(controller, reloads, *, preloads, closed, cached):
    """Assert what a save actually did to the loaded runtime.

    `reloads=True` means the save must have dropped the cached runtime;
    `False` means it must have left it alone. Only a *local* engine also
    preloads -- a remote provider has no model to load, so its runtime is
    rebuilt on the next request instead.
    """
    engine = controller._settings_store._settings.engine
    expected_preloads = [True] if reloads and engine == "local" else []
    if reloads:
        assert closed == [cached], "the changed runtime was not closed"
    else:
        assert closed == [], "an unchanged runtime was closed"
        assert controller._transcriber_cache is cached
        assert controller._pending_transcriber_cache_reset is False
    assert preloads == expected_preloads, (
        f"engine {engine!r} with reloads={reloads} produced {preloads}"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"overlay_opacity_percent": 55},
        {"completion_beep_enabled": True},
        {"history_max_items": 123},
        {"insert_target": "current_window"},
        {"language_mode": "de"},
        {"overlay_corner": "top-left"},
        {"keep_transcript_in_clipboard": True},
        # A remote provider's model/endpoint is not part of a *local* runtime,
        # so changing one must not close the loaded local model.
        {"groq_model": "whisper-large-v3"},
        {"azure_endpoint": "https://example.cognitiveservices.azure.com"},
        {"custom_endpoint": "https://llm-gateway.example.com/v1"},
        {"custom_key_command": "token-helper --print"},
        {"assemblyai_region": "eu"},
        {"deepgram_region": "eu"},
        # The base settings select faster-whisper, which reads neither of
        # these -- they belong to the ONNX runtimes.
        {"local_onnx_device": "cpu"},
        {"keep_onnx_model_loaded": False},
        # faster-whisper read the silence gate only for its removed
        # streaming path; batch applies it before the transcriber runs.
        {"silence_gate_enabled": False},
        {"silence_gate_threshold": 0.02},
    ],
    ids=lambda change: next(iter(change)),
)
def test_a_save_that_does_not_change_the_runtime_keeps_the_loaded_model(change):
    """Saving an unrelated setting must not close and reload the model.

    Every save used to reset the transcriber cache, so changing the overlay
    opacity or a beep tone threw away a multi-gigabyte local model and preloaded
    the identical one again.
    """
    settings = _RUNTIME_BASE_SETTINGS
    controller, app, preloads, closed, cached = _controller_with_loaded_model(settings)

    saved = replace(settings, **change)
    # Guard against a parameter that happens to repeat the default: it would
    # make this test pass without changing anything at all.
    assert saved != settings
    controller._settings_store._settings = saved
    controller.on_settings_changed()

    assert closed == []
    assert controller._transcriber_cache is cached
    assert controller._pending_transcriber_cache_reset is False
    assert preloads == []
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "change",
    [
        {"model_size": "large-v3"},
        {"engine": "groq"},
        {"custom_vocabulary": "Kubernetes, Nemotron"},
        {"model_speech_detection_enabled": True},
        {"model_dir": "D:/models"},
        {"offline_mode": True},
    ],
    ids=lambda change: next(iter(change)),
)
def test_a_save_that_changes_the_runtime_drops_the_loaded_model(change):
    """Anything a transcriber is constructed from must still invalidate it."""
    settings = _RUNTIME_BASE_SETTINGS
    controller, app, _preloads, closed, cached = _controller_with_loaded_model(settings)

    saved = replace(settings, **change)
    assert controller._transcriber_identity(saved) != controller._transcriber_identity(
        settings
    )
    controller._settings_store._settings = saved
    controller.on_settings_changed()

    assert closed == [cached]
    assert controller._transcriber_cache is None
    controller.shutdown()
    _ = app


# Which settings each *local* runtime is actually built from. "local" is five
# different transcriber classes, so scoping the identity by engine alone still
# reloaded a 670 MB Parakeet model when a faster-whisper-only field changed.
_LOCAL_RUNTIME_FIELDS = [
    # (model_size, change, must_reload)
    ("large-v3-turbo", {"custom_vocabulary": "Kubernetes"}, True),
    ("large-v3-turbo", {"vad_enabled": True}, False),
    ("large-v3-turbo", {"model_speech_detection_enabled": True}, True),
    ("large-v3-turbo", {"silence_gate_threshold": 0.02}, False),
    ("large-v3-turbo", {"silence_gate_enabled": False}, False),
    ("large-v3-turbo", {"local_onnx_device": "cpu"}, False),
    ("large-v3-turbo", {"keep_onnx_model_loaded": False}, False),
    ("parakeet-tdt-0.6b-v3", {"offline_mode": True}, True),
    ("parakeet-tdt-0.6b-v3", {"model_dir": "D:/models"}, True),
    ("parakeet-tdt-0.6b-v3", {"custom_vocabulary": "Kubernetes"}, False),
    ("parakeet-tdt-0.6b-v3", {"model_speech_detection_enabled": True}, False),
    ("parakeet-tdt-0.6b-v3", {"silence_gate_threshold": 0.02}, False),
    ("parakeet-tdt-0.6b-v3", {"local_onnx_device": "cpu"}, False),
    ("parakeet-tdt-0.6b-v3", {"keep_onnx_model_loaded": False}, False),
    ("nemotron-3.5-asr-streaming-0.6b-int4", {"vad_enabled": True}, False),
    (
        "nemotron-3.5-asr-streaming-0.6b-int4",
        {"model_speech_detection_enabled": True},
        True,
    ),
    ("nemotron-3.5-asr-streaming-0.6b-int4", {"local_onnx_device": "cpu"}, True),
    ("nemotron-3.5-asr-streaming-0.6b-int4", {"offline_mode": True}, True),
    ("nemotron-3.5-asr-streaming-0.6b-int4", {"model_dir": "D:/models"}, True),
    ("nemotron-3.5-asr-streaming-0.6b-int4", {"custom_vocabulary": "K8s"}, False),
    ("nemotron-3.5-asr-streaming-0.6b-int4", {"keep_onnx_model_loaded": False}, False),
    (
        "nemotron-3.5-asr-streaming-0.6b-int4",
        {"silence_gate_threshold": 0.02},
        False,
    ),
    ("nemotron-3.5-asr-streaming-0.6b-int4", {"silence_gate_enabled": False}, False),
    ("cohere-transcribe-03-2026", {"local_onnx_device": "cpu"}, True),
    ("cohere-transcribe-03-2026", {"keep_onnx_model_loaded": False}, True),
    ("cohere-transcribe-03-2026", {"offline_mode": True}, True),
    ("cohere-transcribe-03-2026", {"model_dir": "D:/models"}, True),
    ("cohere-transcribe-03-2026", {"custom_vocabulary": "Kubernetes"}, False),
    ("cohere-transcribe-03-2026", {"model_speech_detection_enabled": True}, False),
    ("cohere-transcribe-03-2026", {"silence_gate_threshold": 0.02}, False),
    ("cohere-transcribe-03-2026", {"silence_gate_enabled": False}, False),
    ("parakeet-tdt-0.6b-v3", {"silence_gate_enabled": False}, False),
    # The Granite CTC graph takes the same four constructor arguments as
    # onnx-asr and reads nothing else.
    ("granite-5.0-470m-turboctc-multi", {"offline_mode": True}, True),
    ("granite-5.0-470m-turboctc-multi", {"model_dir": "D:/models"}, True),
    ("granite-5.0-470m-turboctc-multi", {"custom_vocabulary": "Kubernetes"}, False),
    (
        "granite-5.0-470m-turboctc-multi",
        {"model_speech_detection_enabled": True},
        False,
    ),
    ("granite-5.0-470m-turboctc-multi", {"silence_gate_threshold": 0.02}, False),
    ("granite-5.0-470m-turboctc-multi", {"silence_gate_enabled": False}, False),
    ("granite-5.0-470m-turboctc-multi", {"local_onnx_device": "cpu"}, False),
    ("granite-5.0-470m-turboctc-multi", {"keep_onnx_model_loaded": False}, False),
    # The device a benchmark measured as fastest decides which device `auto`
    # starts with, so for the two runtimes that read a device it is part of
    # what the runtime was built from.
    (
        "cohere-transcribe-03-2026",
        {"onnx_auto_preferred_devices": {"cohere-transcribe-03-2026": "cpu"}},
        True,
    ),
    (
        "nemotron-3.5-asr-streaming-0.6b-int4",
        {
            "onnx_auto_preferred_devices": {
                "nemotron-3.5-asr-streaming-0.6b-int4": "cpu"
            }
        },
        True,
    ),
    # A result for a model that is not the selected one changes nothing about
    # the loaded runtime -- and one benchmark run measures several models, so
    # this is the common case rather than an exotic one.
    (
        "cohere-transcribe-03-2026",
        {"onnx_auto_preferred_devices": {"granite-speech-5.0-2b": "cpu"}},
        False,
    ),
    # Measured as fastest, and already the device this chain starts with:
    # the order is unchanged, so tearing the model down would buy nothing.
    (
        "cohere-transcribe-03-2026",
        {"onnx_auto_preferred_devices": {"cohere-transcribe-03-2026": "webgpu"}},
        False,
    ),
    (
        "nemotron-3.5-asr-streaming-0.6b-int4",
        {
            "onnx_auto_preferred_devices": {
                "nemotron-3.5-asr-streaming-0.6b-int4": "dml"
            }
        },
        False,
    ),
    # The runtimes that take no device at all never see it, whatever a
    # hand-edited file holds for them.
    (
        "large-v3-turbo",
        {"onnx_auto_preferred_devices": {"large-v3-turbo": "cpu"}},
        False,
    ),
    (
        "parakeet-tdt-0.6b-v3",
        {"onnx_auto_preferred_devices": {"parakeet-tdt-0.6b-v3": "cpu"}},
        False,
    ),
    (
        "granite-5.0-470m-turboctc-multi",
        {"onnx_auto_preferred_devices": {"granite-5.0-470m-turboctc-multi": "cpu"}},
        False,
    ),
]


@pytest.mark.parametrize(
    ("model_size", "change", "reloads"),
    _LOCAL_RUNTIME_FIELDS,
    ids=[f"{model}-{next(iter(change))}" for model, change, _ in _LOCAL_RUNTIME_FIELDS],
)
def test_a_local_identity_reads_only_what_its_own_runtime_takes(
    model_size, change, reloads
):
    """`_create_local_transcriber` picks one of five classes, each with its own
    constructor arguments. The identity has to follow that split, or a setting
    one runtime never receives still costs the others a full reload."""
    settings = replace(_RUNTIME_BASE_SETTINGS, model_size=model_size)
    saved = replace(settings, **change)
    # Guard against a parameter that repeats the current value, which would
    # make the "no reload" half pass without testing anything.
    assert saved != settings

    controller, app, preloads, closed, cached = _controller_with_loaded_model(settings)
    controller._settings_store._settings = saved
    controller.on_settings_changed()

    # Asserted on the observable outcome rather than on the identity tuple:
    # an identity that changed but did not reach the cache reset, or a reset
    # that ran without a preload, would both pass a bare identity comparison.
    _assert_reload_outcome(
        controller, reloads, preloads=preloads, closed=closed, cached=cached
    )
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("first", "second", "reloads"),
    [
        # ORT GenAI has no WebGPU provider, so all three GPU flavours resolve
        # to the same `("dml",)` and build a byte-identical runtime. The
        # General tab's own note tells the user that verbatim, so switching
        # between them is a realistic thing to do -- and it closed the loaded
        # 793 MB model and preloaded the identical one again.
        ("gpu", "dml", False),
        ("gpu", "webgpu", False),
        ("dml", "webgpu", False),
        # These really are different provider orders.
        ("auto", "cpu", True),
        ("gpu", "cpu", True),
    ],
    ids=lambda value: value if isinstance(value, str) else str(value),
)
def test_nemotron_reloads_only_when_the_resolved_provider_order_changes(
    first, second, reloads
):
    """The identity must hold what the constructor receives, not the picker
    value: the factory passes `nemotron_provider_order(...)`, which collapses
    every GPU policy onto DirectML."""
    settings = replace(
        _RUNTIME_BASE_SETTINGS,
        model_size="nemotron-3.5-asr-streaming-0.6b-int4",
        local_onnx_device=first,
    )
    saved = replace(settings, local_onnx_device=second)
    assert saved != settings

    controller, app, preloads, closed, cached = _controller_with_loaded_model(settings)
    controller._settings_store._settings = saved
    controller.on_settings_changed()

    # Asserted on the observable outcome rather than on the identity tuple:
    # an identity that changed but did not reach the cache reset, or a reset
    # that ran without a preload, would both pass a bare identity comparison.
    _assert_reload_outcome(
        controller, reloads, preloads=preloads, closed=closed, cached=cached
    )
    controller.shutdown()
    _ = app


def test_a_save_that_changes_the_model_starts_a_preload():
    settings = _RUNTIME_BASE_SETTINGS
    controller, app, preloads, _closed, _cached = _controller_with_loaded_model(
        settings
    )

    controller._settings_store._settings = replace(settings, model_size="large-v3")
    controller.on_settings_changed()

    assert preloads == [True]
    controller.shutdown()
    _ = app


def test_a_save_retries_a_preload_that_previously_failed():
    """A failed model is retried on the next save even if nothing changed.

    A save is exactly when the user expects a fix (a freed disk, a repaired
    download) to be picked up.
    """
    settings = _RUNTIME_BASE_SETTINGS
    controller, app, preloads, _closed, _cached = _controller_with_loaded_model(
        settings
    )
    with controller._preload_result_lock:
        controller._preload_results[controller._model_preload_key(settings)] = (
            controller._preload_generation,
            "Model failed to load.",
        )

    controller.on_settings_changed()

    assert preloads == [True]
    controller.shutdown()
    _ = app


def test_invalidate_transcriber_credentials_drops_the_runtime_using_that_key():
    """A replaced API key is invisible in AppSettings, so it needs its own path.

    ``has_*_key`` only flips when a key is added or removed; overwriting one
    with a different value leaves the settings snapshot byte-identical.
    """
    settings = replace(_RUNTIME_BASE_SETTINGS, engine="groq", has_groq_key=True)
    controller, app, _preloads, closed, cached = _controller_with_loaded_model(settings)

    controller.invalidate_transcriber_credentials(["groq"])

    assert closed == [cached]
    assert controller._transcriber_cache is None
    controller.shutdown()
    _ = app


def test_an_api_key_change_never_unloads_a_local_model():
    """A local model reads no API key, so a key change must not cost a reload.

    Selecting the remote provider later changes ``settings.engine``, which the
    transcriber identity does see; until then the loaded model is untouched.
    """
    settings = _RUNTIME_BASE_SETTINGS
    controller, app, preloads, closed, cached = _controller_with_loaded_model(settings)

    controller.invalidate_transcriber_credentials(["openai"])

    assert closed == []
    assert controller._transcriber_cache is cached
    assert controller._pending_transcriber_cache_reset is False
    assert preloads == []
    controller.shutdown()
    _ = app


def test_a_key_change_for_another_provider_keeps_the_loaded_runtime():
    """A Groq runtime does not care about an OpenAI key."""
    settings = replace(_RUNTIME_BASE_SETTINGS, engine="groq", has_groq_key=True)
    controller, app, _preloads, closed, cached = _controller_with_loaded_model(settings)

    controller.invalidate_transcriber_credentials(["openai", "deepgram"])

    assert closed == []
    assert controller._transcriber_cache is cached
    controller.shutdown()
    _ = app


def test_every_remote_engine_is_in_both_identity_maps():
    """A new engine must appear in both maps, or its identity is silently wrong.

    `_transcriber_identity` falls back to the *local* branch for an engine it
    does not recognize, which produces an identity with no model and no key
    flag -- so changing that provider's model would never rebuild its runtime,
    and two settings that differ only in the custom vocabulary would compare
    equal while `create_transcriber` still passes it through.
    """
    remote = set(VALID_ENGINES) - {DEFAULT_ENGINE}

    assert set(controller_module._ENGINE_MODEL_FIELDS) == remote
    assert set(controller_module._ENGINE_KEY_FLAGS) == remote
    # The names must resolve, too: a typo would read a default forever.
    defaults = AppSettings()
    for engine in remote:
        assert hasattr(defaults, controller_module._ENGINE_MODEL_FIELDS[engine])
        assert hasattr(defaults, controller_module._ENGINE_KEY_FLAGS[engine])


def test_the_engine_field_maps_are_the_stores_own():
    """One map of model fields and one of region fields, both owned by the
    settings store; the controller and the Settings dialog read the same
    objects rather than keeping copies that have to be edited in step."""
    import stt_app.settings_store as store_module

    assert controller_module._ENGINE_MODEL_FIELDS is store_module._REMOTE_MODEL_FIELDS
    assert controller_module._ENGINE_REGION_FIELDS is store_module._REMOTE_REGION_FIELDS


def test_every_region_field_names_a_setting_of_a_remote_engine():
    """A typo in the region map would read the default host forever."""
    remote = set(VALID_ENGINES) - {DEFAULT_ENGINE}
    defaults = AppSettings()
    for engine, field in controller_module._ENGINE_REGION_FIELDS.items():
        assert engine in remote
        assert hasattr(defaults, field), field


@pytest.mark.parametrize("engine", sorted(set(VALID_ENGINES) - {DEFAULT_ENGINE}))
def test_each_remote_engine_reads_its_own_model_field_and_key_flag(engine):
    """Every provider, not just the three that happened to be parametrized."""
    controller, app, _preloads, _closed, _cached = _controller_with_loaded_model(
        replace(_RUNTIME_BASE_SETTINGS, engine=engine)
    )
    settings = replace(_RUNTIME_BASE_SETTINGS, engine=engine)
    base = controller._transcriber_identity(settings)

    model_field = controller_module._ENGINE_MODEL_FIELDS[engine]
    key_flag = controller_module._ENGINE_KEY_FLAGS[engine]
    own_model = replace(settings, **{model_field: "some-other-model"})
    own_key = replace(settings, **{key_flag: not getattr(settings, key_flag)})

    assert controller._transcriber_identity(own_model) != base
    assert controller._transcriber_identity(own_key) != base
    for other, other_flag in controller_module._ENGINE_KEY_FLAGS.items():
        if other == engine:
            continue
        foreign = replace(settings, **{other_flag: not getattr(settings, other_flag)})
        assert controller._transcriber_identity(foreign) == base, other
    controller.shutdown()
    _ = app


def test_the_identity_field_order_is_not_load_bearing():
    """Nothing may read ``_TranscriberIdentity`` positionally.

    It is a NamedTuple, so ``key[1]`` compiles and returns *a* value; the
    resume teardown used to read the model that way. Inserting a field would
    have moved it onto a speech-detection flag and silently stopped closing the GPU
    runtime on resume. This asserts the current order so that a future insert
    fails here -- next to the reminder -- instead of in that teardown.
    """
    assert controller_module._TranscriberIdentity._fields[:2] == (
        "engine",
        "model_size",
    )
    # And that the readers use names, not indices.
    source = Path(controller_module.__file__).read_text(encoding="utf-8")
    assert "cache_key[" not in source
    assert "cached_key[" not in source


def test_a_bare_provider_string_is_not_iterated_character_by_character():
    """``providers="groq"`` must name one provider, not four letters.

    A string is iterable, so the membership test compared ``"groq"`` against
    ``{"g", "r", "o", "q"}``: the runtime whose key had just been replaced was
    the one case that silently kept running.
    """
    settings = replace(_RUNTIME_BASE_SETTINGS, engine="groq", has_groq_key=True)
    controller, app, _preloads, closed, cached = _controller_with_loaded_model(settings)

    controller.invalidate_transcriber_credentials("groq")

    assert closed == [cached]
    assert controller._transcriber_cache is None
    controller.shutdown()
    _ = app


def test_a_cache_key_that_is_not_an_identity_invalidates_unconditionally():
    """An unrecognized key must fail towards dropping a stale credential.

    The engine is read off the key, so a key of another shape has no engine to
    compare and would otherwise leave a runtime holding a revoked API key.
    """
    settings = replace(_RUNTIME_BASE_SETTINGS, engine="groq", has_groq_key=True)
    controller, app, _preloads, closed, cached = _controller_with_loaded_model(settings)
    controller._transcriber_cache_key = ("groq", "whisper-large-v3-turbo")

    controller.invalidate_transcriber_credentials(["openai"])

    assert closed == [cached]
    assert controller._transcriber_cache is None
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("engine", "change", "reloads"),
    [
        ("groq", {"groq_model": "whisper-large-v3"}, True),
        ("groq", {"openai_model": "gpt-4o-transcribe"}, False),
        ("groq", {"model_size": "large-v3"}, False),
        ("groq", {"has_groq_key": True}, True),
        (
            "azure",
            {"azure_endpoint": "https://other.cognitiveservices.azure.com"},
            True,
        ),
        ("azure", {"azure_speech_model": "mai-transcribe-1"}, True),
        ("azure", {"groq_model": "whisper-large-v3"}, False),
        ("azure", {"allow_insecure_key_storage": True}, True),
        ("openai", {"openai_model": "gpt-4o-transcribe"}, True),
        ("openai", {"custom_vocabulary": "Kubernetes"}, True),
        # ElevenLabs exposes no biasing input, so the term list never reaches it.
        ("elevenlabs", {"custom_vocabulary": "Kubernetes"}, False),
        ("elevenlabs", {"model_size": "large-v3"}, False),
        ("custom", {"custom_endpoint": "http://localhost:8000/v1"}, True),
        ("custom", {"custom_api_mode": "chat"}, True),
        ("custom", {"custom_key_command": "token-helper --print"}, True),
        ("custom", {"custom_model": "gemini-2.5-flash"}, True),
        ("custom", {"custom_vocabulary": "Kubernetes"}, True),
        (
            "custom",
            {"azure_endpoint": "https://other.cognitiveservices.azure.com"},
            False,
        ),
        ("groq", {"custom_key_command": "token-helper --print"}, False),
        # The engines that split a long recording judge an empty part by it.
        ("openai", {"silence_gate_threshold": 0.02}, True),
        ("groq", {"silence_gate_threshold": 0.02}, True),
        ("azure", {"silence_gate_threshold": 0.02}, True),
        ("custom", {"silence_gate_threshold": 0.02}, True),
        ("deepgram", {"silence_gate_threshold": 0.02}, False),
        ("elevenlabs", {"silence_gate_threshold": 0.02}, False),
        # The data-residency host is baked into the provider at construction.
        ("assemblyai", {"assemblyai_region": "eu"}, True),
        ("deepgram", {"deepgram_region": "eu"}, True),
        ("assemblyai", {"deepgram_region": "eu"}, False),
        ("deepgram", {"assemblyai_region": "eu"}, False),
        ("groq", {"assemblyai_region": "eu"}, False),
        ("speechmatics", {"speechmatics_region": "us1"}, True),
        ("speechmatics", {"speechmatics_model": "enhanced"}, True),
        ("speechmatics", {"silence_gate_threshold": 0.02}, True),
        ("assemblyai", {"speechmatics_region": "us1"}, False),
        ("mistral", {"mistral_model": "voxtral-mini-2602-x"}, True),
        ("mistral", {"custom_vocabulary": "Kubernetes"}, True),
        ("mistral", {"silence_gate_threshold": 0.02}, True),
        ("meta", {"custom_vocabulary": "Kubernetes"}, True),
        ("meta", {"silence_gate_threshold": 0.02}, True),
        ("meta", {"mistral_model": "voxtral-small-transcribe-3"}, False),
        ("gemini", {"gemini_model": "gemini-4-transcribe"}, True),
        ("gemini", {"custom_vocabulary": "Kubernetes"}, True),
        ("gemini", {"silence_gate_threshold": 0.02}, True),
        ("gemini", {"has_gemini_key": True}, True),
        ("gemini", {"meta_model": "muse-voice-transcribe-2.0"}, False),
        ("meta", {"has_gemini_key": True}, False),
        ("soniox", {"soniox_region": "eu"}, True),
        ("soniox", {"custom_vocabulary": "Kubernetes"}, True),
        ("soniox", {"silence_gate_threshold": 0.02}, True),
        ("assemblyai", {"soniox_region": "eu"}, False),
        ("soniox", {"speechmatics_region": "us1"}, False),
        ("openrouter", {"openrouter_model": "google/chirp-3"}, True),
        ("openrouter", {"custom_vocabulary": "Kubernetes"}, True),
        ("openrouter", {"silence_gate_threshold": 0.02}, True),
        # The custom endpoint's own fields are not the OpenRouter engine's.
        ("openrouter", {"custom_endpoint": "http://x/v1"}, False),
        ("openrouter", {"custom_model": "whisper-1"}, False),
        ("custom", {"openrouter_model": "google/chirp-3"}, False),
        # Melia 1 has no custom dictionary; Enhanced has one.
        ("speechmatics", {"custom_vocabulary": "Kubernetes"}, False),
    ],
    ids=lambda value: value if isinstance(value, str) else str(value),
)
def test_a_remote_identity_reads_only_the_fields_that_engine_uses(
    engine, change, reloads
):
    """Each engine's identity must cover its own constructor arguments only.

    Listing every provider's model field for every engine would reload a Groq
    runtime because an unrelated Azure endpoint was typed in; omitting one
    would keep a runtime built from the previous value.
    """
    settings = replace(_RUNTIME_BASE_SETTINGS, engine=engine)
    saved = replace(settings, **change)
    # Guard against a parameter that repeats the current value: it would make
    # the "no reload" half pass without testing anything.
    assert saved != settings

    controller, app, preloads, closed, cached = _controller_with_loaded_model(settings)
    controller._settings_store._settings = saved
    controller.on_settings_changed()

    # Asserted on the observable outcome rather than on the identity tuple:
    # an identity that changed but did not reach the cache reset, or a reset
    # that ran without a preload, would both pass a bare identity comparison.
    _assert_reload_outcome(
        controller, reloads, preloads=preloads, closed=closed, cached=cached
    )
    controller.shutdown()
    _ = app


def test_a_condemned_runtime_is_preloaded_again_even_though_the_key_matches():
    """The cache key alone is not enough to call a runtime ready.

    A runtime that is still in use but already condemned
    (`_pending_transcriber_cache_reset`) is closed the moment its last owner
    releases it, so the matching cache key describes a model that is about to
    disappear. Without this branch the save that condemned it would skip the
    preload and the next dictation would load the model on the hotkey press.
    """
    settings = _RUNTIME_BASE_SETTINGS
    controller, app, _preloads, _closed, _cached = _controller_with_loaded_model(
        settings
    )
    # Exactly the state that makes every other branch say "no preload needed":
    # a successful result for this key and a cache key that matches it.
    assert controller._local_model_preload_needed(settings) is False

    with controller._transcriber_runtime_state_lock:
        controller._pending_transcriber_cache_reset = True

    assert controller._local_model_preload_needed(settings) is True
    controller.shutdown()
    _ = app


def test_a_remote_engine_never_asks_for_a_local_preload():
    """Both call sites check the engine too, so this is the helper's own
    guard: it must not be dropped on the assumption a caller always checks."""
    settings = replace(_RUNTIME_BASE_SETTINGS, engine="groq")
    controller, app, _preloads, _closed, _cached = _controller_with_loaded_model(
        settings
    )
    # Without this the stored "already preloaded" result answers first and the
    # engine guard is never reached.
    with controller._preload_result_lock:
        controller._preload_results.clear()

    assert controller._local_model_preload_needed(settings) is False
    controller.shutdown()
    _ = app


def test_a_failed_live_insert_offers_the_same_words_again():
    """`apply_partial_append_only` commits the words as it hands them over.

    So a paste that failed loses them for good unless the commit is taken
    back: the locked prefix can only move forward, and it would never offer
    that text again. The usual cause is a modifier key still held down, which
    turns the injected Ctrl+V into Ctrl+Alt+V -- transient, and fatal only
    because the words are gone. Nothing tested the call site; the unit
    `rollback_commit` was covered on its own.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
        keep_transcript_in_clipboard=False,
    )
    inserter = FakeTextInserter(should_fail=True)
    focus_helper = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    controller._streaming_recording = True
    controller._audio_capture = object()
    controller._target_window_handle = focus_helper.captured
    controller._target_focus_signature = focus_helper.capture_target_signature()

    # The locked prefix needs two partials to agree before anything is
    # inserted, so the failing paste is the one the second partial triggers.
    controller._on_transcription_partial("hello world this is")
    controller._on_transcription_partial("hello world this is working now")
    assert [call[0] for call in inserter.calls] == ["hello world"], inserter.calls

    inserter.should_fail = False
    controller._on_transcription_partial("hello world this is working now today")

    assert [call[0] for call in inserter.calls] == [
        "hello world",
        "hello world this is",
    ], (
        "the words from the failed paste were never offered again, so they "
        f"exist only in history: {inserter.calls}"
    )
    controller.shutdown()
    _ = app


def test_a_streaming_abort_over_rejected_inserts_says_why(monkeypatch):
    """WM_PASTE mode into a Chromium window is refused on every live insert.
    The abort said only "kept rejecting inserted text", so the one fix --
    Paste mode Auto -- was nowhere on screen."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
        keep_transcript_in_clipboard=False,
    )
    reason = (
        "Chrome_WidgetWin_1 windows (Chromium and Electron apps) ignore WM_PASTE, "
        "so the transcript was not pasted. Set Paste mode to Auto to paste with Ctrl+V."
    )
    inserter = FakeTextInserter()

    def _refused(
        text, target_hwnd=None, paste_mode="auto", restore_clipboard=True, **_kwargs
    ):
        inserter.calls.append((text, target_hwnd, paste_mode))
        raise TextInsertionError(reason)

    inserter.insert_text_with_options = _refused
    focus_helper = FakeWindowFocusHelper()
    controller = DictationController(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus_helper,
    )
    aborts: list[str] = []
    monkeypatch.setattr(
        controller,
        "_request_stream_abort",
        lambda message, beep: aborts.append(message),
    )
    controller._streaming_recording = True
    controller._audio_capture = object()
    controller._target_window_handle = focus_helper.captured
    controller._target_focus_signature = focus_helper.capture_target_signature()

    for partial in (
        "hello world this is",
        "hello world this is working now",
        "hello world this is working now today",
        "hello world this is working now today again",
    ):
        controller._on_transcription_partial(partial)
        if aborts:
            break

    assert len(aborts) == 1
    assert "kept rejecting inserted text" in aborts[0]
    assert reason in aborts[0]
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("label", "helper_kind"),
    [
        ("a helper that records it", "records"),
        ("a helper that raises", "raises"),
        ("a helper without the method", "absent"),
    ],
)
def test_note_foreground_window_is_forwarded_and_never_raises(label, helper_kind):
    """The tray calls this on the way into a menu; it must not be able to fail.

    Its whole job is to catch the last moment the user's own window is still
    in front. It runs from a Qt slot on a path that has nothing to report to,
    so a helper that raises must be swallowed rather than take the menu with
    it -- while a helper that works must actually be called, or the tray fix
    is decoration.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    focus = FakeWindowFocusHelper()
    calls: list[int] = []
    if helper_kind == "records":
        focus.note_foreground_window = lambda: calls.append(1)
    elif helper_kind == "raises":

        def _boom():
            calls.append(1)
            raise OSError("GetForegroundWindow failed")

        focus.note_foreground_window = _boom

    controller = DictationController(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=FakeHotkeyManager(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        logger=logging.getLogger("test.controller"),
        window_focus_helper=focus,
    )
    try:
        controller.note_foreground_window()
    finally:
        controller.shutdown()

    expected = 0 if helper_kind == "absent" else 1
    assert len(calls) == expected, label
    _ = app


# ---------------------------------------------------------------------------
# The Edit target and the last-recording identity (2026-09-12 review, F05/F06)
# ---------------------------------------------------------------------------


def _patch_edit_dialog(monkeypatch, get_text):
    monkeypatch.setattr(
        "stt_app.transcript_edit_dialog.TranscriptEditDialog.get_text",
        staticmethod(get_text),
    )


def test_an_edit_saved_while_a_newer_result_arrived_lands_on_the_offered_entry(
    monkeypatch, tmp_path
):
    """`get_text` runs a modal `exec()`, i.e. a nested Qt loop, and the
    transcription-ready signal is a queued connection, so a result that
    finishes during the edit is delivered inside the dialog."""
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    overlay = FakeOverlay()
    controller, _app = make_controller(history_store=history_store, overlay=overlay)
    offered = []

    def get_text(parent, text):
        offered.append(text)
        controller._target_window_handle = 987
        controller._on_transcription_ready("transcript B.")
        return "Edited transcript A"

    _patch_edit_dialog(monkeypatch, get_text)
    try:
        controller._target_window_handle = 987
        controller._on_transcription_ready("transcript A.")

        assert controller.edit_last_transcript() is True

        assert offered == ["transcript A."]
        assert [entry.text for entry in history_store.load()] == [
            "Edited transcript A",
            "transcript B.",
        ]
        # B owns the overlay now: the edit neither repaints it nor takes the
        # Copy/Edit pair back to A.
        assert controller._last_transcript == "transcript B."
        assert controller._last_history_entry.text == "transcript B."
        assert overlay.states[-1] == ("Done", "transcript B.")
    finally:
        controller.shutdown()


def test_a_refused_history_append_cannot_edit_the_previous_transcript(
    monkeypatch, tmp_path
):
    history = TranscriptHistoryStore(tmp_path / "history.json")
    controller, _app = make_controller(history_store=history)
    offered = []
    _patch_edit_dialog(
        monkeypatch, lambda _parent, text: offered.append(text) or "Edited B"
    )

    def refuse_write(*_args):
        raise OSError("history is temporarily read-only")

    try:
        controller._on_transcription_ready("Transcript A")
        with monkeypatch.context() as patch:
            patch.setattr(history, "add_entry", refuse_write)
            controller._on_transcription_ready("Transcript B")

        assert controller._last_transcript == "Transcript B"
        assert controller.edit_last_transcript() is False
        assert offered == []
        assert [entry.text for entry in history.load()] == ["Transcript A"]
    finally:
        controller.shutdown()


def test_a_missing_edit_target_is_refused_before_the_dialog_opens(monkeypatch):
    overlay = FakeOverlay()
    controller, _app = make_controller(overlay=overlay)
    opened = []
    _patch_edit_dialog(monkeypatch, lambda parent, text: opened.append(text) or "x")
    try:
        controller._last_transcript = "orphan transcript"
        controller._last_history_entry = None

        assert controller.edit_last_transcript() is False

        assert opened == []
        assert "No saved history entry" in overlay.states[-1][1]
    finally:
        controller.shutdown()


def test_a_rescued_streaming_partial_moves_the_edit_target_with_the_text(
    monkeypatch, tmp_path
):
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    controller, _app = make_controller(history_store=history_store)
    _patch_edit_dialog(monkeypatch, lambda parent, text: "edited partial")
    try:
        controller._on_transcription_ready("transcript A.")
        job = controller._register_transcription_job(
            5, controller._settings, "streaming"
        )
        job.stashed_partial = "rescued partial"
        controller._finish_transcription_job(5)

        assert controller._last_transcript == "rescued partial"
        assert controller._last_history_entry.text == "rescued partial"

        assert controller.edit_last_transcript() is True
        assert [entry.text for entry in history_store.load()] == [
            "transcript A.",
            "edited partial",
        ]
    finally:
        controller.shutdown()


def test_a_failed_queued_insert_moves_the_edit_target_with_the_transcript(
    monkeypatch, tmp_path
):
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    inserter = FakeTextInserter()
    controller, _app = make_controller(
        history_store=history_store, text_inserter=inserter
    )
    _patch_edit_dialog(monkeypatch, lambda parent, text: "Edited queued transcript B")
    try:
        controller._on_transcription_ready("transcript A.")
        inserter.should_fail = True
        job = controller._register_transcription_job(77, controller._settings, "batch")
        controller._handle_background_transcription_ready(job, "queued transcript B.")

        assert controller._last_transcript == "queued transcript B."
        assert controller._last_history_entry.text == "queued transcript B."

        inserter.should_fail = False
        assert controller.edit_last_transcript() is True
        assert [entry.text for entry in history_store.load()] == [
            "transcript A.",
            "Edited queued transcript B",
        ]
    finally:
        controller.shutdown()


def test_a_coalesced_insert_failure_offers_no_single_entry_to_edit(
    monkeypatch, tmp_path
):
    """One paste of several queued transcripts has no one history entry."""
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    overlay = FakeOverlay()
    controller, _app = make_controller(history_store=history_store, overlay=overlay)
    opened = []
    _patch_edit_dialog(monkeypatch, lambda parent, text: opened.append(text) or "x")
    try:
        controller._on_transcription_ready("transcript A.")
        job = controller._register_transcription_job(78, controller._settings, "batch")
        # The first job of the flush brings its own entry; the joined text is
        # still not that entry's text.
        job.history_entry = controller._append_transcript_history(
            "queued B", job.settings, "batch"
        )
        assert job.history_entry is not None

        claimed = controller._report_background_insertion_failure(
            job, "queued B queued C", job_count=2
        )

        assert claimed is True
        assert controller._last_transcript == "queued B queued C"
        assert controller._last_history_entry is None
        assert controller.edit_last_transcript() is False
        assert opened == []
        assert "No saved history entry" in overlay.states[-1][1]
        assert [entry.text for entry in history_store.load()] == [
            "transcript A.",
            "queued B",
        ]
    finally:
        controller.shutdown()


def test_the_completion_mark_carries_the_job_recording_id_or_none():
    """A job's mark carries its own recording id; a job with none marks
    nothing -- bytes the store never received, or a slot it could not name
    -- and only the no-job write is unconditional. An empty id used to keep
    the unconditional write, which relabelled or deleted whatever the slot
    held when the job ended (the wave-18 reach lens)."""
    store = FakeLastRecordingStore()
    controller, _app = make_controller(last_recording_store=store)
    try:
        settings = controller._settings
        known = controller._register_transcription_job(
            1, settings, "batch", source_recording_id="rec-a"
        )
        unknown = controller._register_transcription_job(2, settings, "batch")
        retained = controller._register_transcription_job(
            3, settings, "batch", source_recording_id=""
        )
        assert unknown.marks_last_recording is False
        assert retained.marks_last_recording is False

        controller._mark_last_recording_completed(known, "text")
        controller._mark_last_recording_completed(unknown, "text")
        controller._mark_last_recording_completed(None, "text")
        controller._mark_last_recording_completed(retained, "text")

        assert store.completed_ids == ["rec-a", None]
    finally:
        controller.shutdown()


def test_a_foreground_failure_marks_the_jobs_own_recording_failed():
    store = FakeLastRecordingStore()
    controller, _app = make_controller(last_recording_store=store)
    try:
        controller._register_transcription_job(
            9, controller._settings, "batch", source_recording_id="rec-a"
        )
        controller._active_request_token = 9

        controller._on_transcription_failed("model exploded", request_token=9)

        assert store.failed == ["model exploded"]
        assert store.failed_ids == ["rec-a"]
    finally:
        controller.shutdown()


def _sine_wav(level: float, seconds: float = 0.5, rate: int = 16000) -> bytes:
    frames = int(rate * seconds)
    amplitude = int(level * 32767)
    pcm = b"".join(
        struct.pack("<h", int(amplitude * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(frames)
    )
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


class _ScriptedCapture(FakeCapture):
    """Hands out one prepared WAV per recording, in order."""

    queue: list[bytes] = []

    def stop(self, *, drain=True):
        self.stopped = True
        return _ScriptedCapture.queue.pop(0)


class _HeldTranscriber:
    """Blocks inside `transcribe_batch` until released."""

    def __init__(self, text, release, entered, error=None):
        self._text = text
        self._release = release
        self._entered = entered
        self._error = error

    def transcribe_batch(self, _audio_source):
        self._entered.set()
        self._release.wait(timeout=8.0)
        if self._error is not None:
            raise RuntimeError(self._error)
        return self._text

    def set_cancel_check(self, _check):
        return None

    def set_language_mode(self, _mode):
        return None

    def set_progress_callback(self, _callback):
        return None

    def close(self):
        return None


def _pump_until(app, predicate, timeout_s=8.0):
    deadline = time.monotonic() + timeout_s
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    assert predicate(), "the worker's result never reached the controller"


def _an_old_job_finishing_after_a_gated_recording(
    monkeypatch, tmp_path, *, mode, error=None
):
    """Recording A transcribes slowly; recording B is stored and silence-gated
    while A runs; then A finishes (or fails). Returns what is left."""
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    recordings = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    release = threading.Event()
    entered = threading.Event()
    _ScriptedCapture.instances = []
    _ScriptedCapture.queue = [_sine_wav(0.30), _sine_wav(0.0002)]
    monkeypatch.setattr("stt_app.controller.AudioCapture", _ScriptedCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _HeldTranscriber(
            "transcript A.", release, entered, error
        ),
    )
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
        concurrent_transcription_mode=mode,
    )
    assert settings.silence_gate_enabled is True
    assert settings.save_last_wav is False
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        history_store=history_store,
        last_recording_store=recordings,
        overlay=overlay,
        text_inserter=inserter,
    )
    facts = {}
    try:
        controller.toggle_recording()
        controller.toggle_recording()
        assert entered.wait(timeout=8.0), "A's worker never started"
        token_a = controller._active_request_token
        state_a = recordings.load()

        controller.toggle_recording()
        controller.toggle_recording()
        state_b = recordings.load()
        assert state_b.recording_id != state_a.recording_id
        assert state_b.status == "canceled"
        assert recordings.audio_path.is_file()

        release.set()
        _pump_until(app, lambda: token_a not in controller._jobs)

        facts["state_b"] = state_b
        facts["state_after"] = recordings.load()
        facts["audio_after"] = recordings.audio_path.is_file()
        facts["recoverable_after"] = recordings.has_recoverable_recording()
        facts["selectable_after"] = recordings.selectable_path()
        facts["last_transcript"] = controller._last_transcript
        facts["inserted"] = [call[0] for call in inserter.calls]
        facts["history"] = [entry.text for entry in history_store.load()]
        facts["overlay"] = overlay.states[-1]
        facts["retry_bytes"] = controller._last_failed_wav_bytes
    finally:
        release.set()
        controller.shutdown()
    return facts


def _assert_b_is_still_the_recoverable_recording(facts, recordings_audio_path):
    # Byte-identical to the state the gate left: id, status, its own detail.
    assert facts["state_after"] == facts["state_b"]
    assert facts["state_after"].status == "canceled"
    assert facts["audio_after"] is True
    assert facts["recoverable_after"] is True
    assert facts["selectable_after"] == recordings_audio_path


def test_an_old_job_completing_does_not_clear_the_silence_gated_recording(
    monkeypatch, tmp_path
):
    facts = _an_old_job_finishing_after_a_gated_recording(
        monkeypatch, tmp_path, mode=CONCURRENT_TRANSCRIPTION_MODE_INSERT
    )
    _assert_b_is_still_the_recoverable_recording(facts, tmp_path / "last_recording.wav")
    # In insert mode the older result is still delivered as before.
    assert facts["last_transcript"] == "transcript A."
    assert facts["inserted"] == ["transcript A."]
    assert facts["history"] == ["transcript A."]


def test_a_job_demoted_to_history_stays_history_only_after_a_gated_recording(
    monkeypatch, tmp_path
):
    """The silence gate submits nothing for B, so nothing retargets the active
    token; A must still not come back as the live session and paste."""
    facts = _an_old_job_finishing_after_a_gated_recording(
        monkeypatch, tmp_path, mode=CONCURRENT_TRANSCRIPTION_MODE_HISTORY
    )
    _assert_b_is_still_the_recoverable_recording(facts, tmp_path / "last_recording.wav")
    assert facts["inserted"] == []
    assert facts["history"] == ["transcript A."]
    assert facts["last_transcript"] == ""
    assert facts["overlay"][0] == "Done"
    assert facts["overlay"][1].startswith("No speech detected")


def test_an_old_job_failing_does_not_relabel_the_silence_gated_recording(
    monkeypatch, tmp_path
):
    facts = _an_old_job_finishing_after_a_gated_recording(
        monkeypatch,
        tmp_path,
        mode=CONCURRENT_TRANSCRIPTION_MODE_INSERT,
        error="model exploded",
    )
    _assert_b_is_still_the_recoverable_recording(facts, tmp_path / "last_recording.wav")
    assert facts["overlay"][0] == "Error"
    assert "model exploded" in facts["overlay"][1]
    # A's own audio is still offered for Retry, through the in-memory copy.
    assert facts["retry_bytes"] == _sine_wav(0.30)


class _FlushRecordingInserter(FakeTextInserter):
    """A text inserter that can be asked to settle its pending clipboard work."""

    def __init__(self):
        super().__init__()
        self.flushes = 0

    def flush_pending_restore(self):
        self.flushes += 1


class _RaisingFlushInserter(FakeTextInserter):
    """The clipboard is held by another program while the app is quitting."""

    def flush_pending_restore(self):
        raise RuntimeError("the clipboard is open in another program")


def test_shutdown_settles_a_pending_clipboard_restore():
    """The restore after a paste runs on a daemon timer, which exit kills.

    Without this the user's clipboard keeps the last transcript for good --
    quitting right after a dictation is the ordinary way to end one.
    """
    inserter = _FlushRecordingInserter()
    controller, app = make_controller(text_inserter=inserter)

    controller.shutdown()

    assert inserter.flushes == 1
    _ = app


def test_shutdown_tolerates_an_inserter_that_cannot_flush():
    """The inserter is injected, and a shutdown may not be stopped by cleanup.

    A test double without the method at all, and a real one whose flush fails
    because another program holds the clipboard, both have to leave the rest
    of the shutdown to run.
    """
    plain, app = make_controller(text_inserter=FakeTextInserter())
    plain.shutdown()
    assert plain._shutdown_started is True

    raising, _app = make_controller(text_inserter=_RaisingFlushInserter())
    raising.shutdown()
    assert raising._shutdown_started is True
    _ = app


def test_an_edit_is_refused_on_the_overlay_when_history_cannot_be_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """The store refuses rather than writing an empty history back.

    That refusal reaches `edit_last_transcript` as a `StoreUnavailableError`
    on the Qt thread, where nothing caught it: the overlay Edit button did
    nothing at all and a windowed build printed the traceback nowhere. It is
    painted like the three refusals above it, so the pending-insert offer
    survives and the message names the file.
    """
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    overlay = FakeOverlay()
    controller, _app = make_controller(history_store=history_store, overlay=overlay)
    _patch_edit_dialog(monkeypatch, lambda parent, text: "edited transcript")
    try:
        controller._on_transcription_ready("transcript A.")

        with files_no_read_gets_past(
            history_store.path, backup_path(history_store.path)
        ):
            assert controller.edit_last_transcript(None) is False

        state, detail = overlay.states[-1]
        assert state == "Error"
        assert "could not be read" in detail
        assert "history.json" in detail
        # Nothing was written, so the edit is still there to be made again.
        assert [entry.text for entry in history_store.load()] == ["transcript A."]
    finally:
        controller.shutdown()


@pytest.mark.parametrize(
    ("setter", "value", "field", "what"),
    [
        (
            "set_overlay_opacity_percent",
            40,
            "overlay_opacity_percent",
            "The overlay opacity",
        ),
        (
            "set_overlay_always_on_top",
            False,
            "overlay_always_on_top",
            "The overlay pin mode",
        ),
        ("set_language_mode", "de", "language_mode", "The language selection"),
    ],
)
def test_an_overlay_setting_the_store_refuses_to_save_is_reported_on_the_overlay(
    tmp_path, files_no_read_gets_past, setter, value, field, what
):
    """The opacity slider, the pin button and the Lang menu save straight
    to the store, and the store refuses while its file cannot be read.

    That refusal was caught by a bare `except Exception` that only logged
    it: the overlay kept the new value for the session, the file kept the
    old one, and the user learned which of the two was real at the next
    start. The three are the eleventh, twelfth and thirteenth Qt call sites
    of that refusal, and they report it the way the tray's own errors do.
    """
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(
        AppSettings(
            hotkey=FALLBACK_HOTKEY,
            model_size="small",
            overlay_opacity_percent=70,
            overlay_always_on_top=True,
            language_mode="auto",
        )
    )
    overlay = FakeOverlay()
    controller, _app = make_controller(settings_store=settings_store, overlay=overlay)
    on_disk_before = settings_store.path.read_text(encoding="utf-8")
    try:
        with files_no_read_gets_past(
            settings_store.path, backup_path(settings_store.path)
        ):
            getattr(controller, setter)(value)

        state, detail = overlay.states[-1]
        assert state == "Error"
        assert detail.startswith(f"{what} was not saved. "), detail
        assert "settings.json could not be read" in detail
        # The session keeps what the user chose; the file keeps what it had.
        assert getattr(controller.settings, field) == value
        assert settings_store.path.read_text(encoding="utf-8") == on_disk_before
    finally:
        controller.shutdown()


@pytest.mark.parametrize(
    ("setter", "value", "field", "what"),
    [
        (
            "set_overlay_opacity_percent",
            40,
            "overlay_opacity_percent",
            "The overlay opacity",
        ),
        (
            "set_overlay_always_on_top",
            False,
            "overlay_always_on_top",
            "The overlay pin mode",
        ),
        ("set_language_mode", "de", "language_mode", "The language selection"),
    ],
)
def test_an_overlay_setting_refused_during_a_recording_is_reported_through_the_tray(
    monkeypatch, tmp_path, files_no_read_gets_past, setter, value, field, what
):
    """The refusal report must not paint Error over a live recording.

    The opacity slider and the pin button stay enabled while recording, and
    the report above went through `show_overlay_error`, which had no session
    guard: a save refused mid-dictation replaced "Listening" with "Error"
    while the microphone kept recording underneath, and in batch mode nothing
    repaints "Listening" before the stop (the wave-12 reach lens). While a
    session owns the overlay the report is a tray notification.
    """
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(
        AppSettings(
            hotkey=FALLBACK_HOTKEY,
            model_size="small",
            overlay_opacity_percent=70,
            overlay_always_on_top=True,
            language_mode="auto",
        )
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    overlay = FakeOverlay()
    controller, _app = make_controller(settings_store=settings_store, overlay=overlay)
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    on_disk_before = settings_store.path.read_text(encoding="utf-8")
    try:
        controller.start_recording()
        assert controller._audio_capture is not None, "the capture never started"
        assert overlay.state == "Listening", overlay.states
        painted = list(overlay.states)

        with files_no_read_gets_past(
            settings_store.path, backup_path(settings_store.path)
        ):
            getattr(controller, setter)(value)

        assert overlay.states == painted, overlay.states[len(painted) :]
        assert controller._audio_capture is not None
        assert len(tray) == 1, tray
        assert tray[0].startswith(f"{what} was not saved. "), tray[0]
        assert "settings.json could not be read" in tray[0]
        # The session keeps what the user chose; the file keeps what it had.
        assert getattr(controller.settings, field) == value
        assert settings_store.path.read_text(encoding="utf-8") == on_disk_before
    finally:
        controller.shutdown()


def test_an_overlay_error_during_a_transcription_in_flight_goes_to_the_tray(
    monkeypatch, tmp_path
):
    """The tray's copy action with nothing to copy, mid-transcription.

    `_overlay_session_active` also covers a foreground transcription in
    flight; painted there, the refusal replaced "Processing" for a job that
    had not failed, and the job's real result overwrote the Error a moment
    later. Once the session is over the same call paints as before.
    """
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(
        AppSettings(
            hotkey=FALLBACK_HOTKEY,
            model_size="small",
            keep_transcript_in_clipboard=False,
        )
    )
    release = threading.Event()
    entered = threading.Event()
    _ScriptedCapture.instances = []
    _ScriptedCapture.queue = [_sine_wav(0.30)]
    monkeypatch.setattr("stt_app.controller.AudioCapture", _ScriptedCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _HeldTranscriber("transcript.", release, entered),
    )
    overlay = FakeOverlay()
    controller, app = make_controller(settings_store=settings_store, overlay=overlay)
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    try:
        controller.toggle_recording()
        controller.toggle_recording()
        assert entered.wait(timeout=8.0), "the worker never started"
        assert overlay.state == "Processing", overlay.states

        controller.show_overlay_error("No transcript available to copy yet.")

        assert overlay.state == "Processing", overlay.states
        assert tray == ["No transcript available to copy yet."]

        release.set()
        _pump_until(app, lambda: overlay.state == "Done")
        controller.show_overlay_error("No window to insert into.")
        assert overlay.states[-1] == ("Error", "No window to insert into.")
        assert tray == ["No transcript available to copy yet."]
    finally:
        release.set()
        controller.shutdown()


def test_a_re_paste_during_a_transcription_in_flight_pastes_without_touching_the_overlay(
    monkeypatch, tmp_path
):
    """The tray's "Insert transcript again" while a batch result is pending.

    The wave-13 refusal blocked the re-paste for as long as any foreground
    transcription ran, and the owner's field report (2026-10-01) is what that
    cost: with several queued transcriptions on a slow machine the hotkey
    did nothing for minutes. The microphone is closed while a result is
    pending, so a paste interferes with nothing; what the refusal protected
    was the overlay, and that is kept: the paste goes out, "Processing" stays
    on screen, and nothing is painted over the job that has not finished.
    Once the result is on screen the same call pastes that result.
    """
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(
        AppSettings(
            hotkey=FALLBACK_HOTKEY,
            model_size="small",
            keep_transcript_in_clipboard=False,
        )
    )
    release = threading.Event()
    entered = threading.Event()
    _ScriptedCapture.instances = []
    _ScriptedCapture.queue = [_sine_wav(0.30)]
    monkeypatch.setattr("stt_app.controller.AudioCapture", _ScriptedCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _HeldTranscriber(
            "the new transcript.", release, entered
        ),
    )
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    controller, app = make_controller(
        settings_store=settings_store, overlay=overlay, text_inserter=inserter
    )
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    controller._last_transcript = "the previous transcript."
    try:
        controller.toggle_recording()
        controller.toggle_recording()
        assert entered.wait(timeout=8.0), "the worker never started"
        assert overlay.state == "Processing", overlay.states
        painted = list(overlay.states)
        pasted = list(inserter.calls)

        controller.repaste_last_transcript()

        assert inserter.calls == [
            *pasted,
            ("the previous transcript.", 321, "auto"),
        ], inserter.calls
        assert overlay.states == painted, overlay.states[len(painted) :]
        assert tray == []

        release.set()
        _pump_until(app, lambda: overlay.state == "Done")
        assert overlay.state == "Done", overlay.states
        pasted = list(inserter.calls)

        controller.repaste_last_transcript()

        assert inserter.calls == [*pasted, ("the new transcript.", 321, "auto")]
        assert overlay.states[-1] == ("Done", "the new transcript.")
        assert tray == []
    finally:
        release.set()
        controller.shutdown()
    _ = app


class _FailHoldSucceedTranscriber:
    """Call 1 fails at once, call 2 blocks until released, call 3 succeeds."""

    def __init__(self, release, entered):
        self._release = release
        self._entered = entered
        self.calls = 0

    def transcribe_batch(self, _audio_source):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("W failed")
        if self.calls == 2:
            self._entered.set()
            self._release.wait(timeout=8.0)
            return "transcript A."
        return "retry of W succeeded."

    def set_cancel_check(self, _check):
        return None

    def set_language_mode(self, _mode):
        return None

    def set_progress_callback(self, _callback):
        return None

    def close(self):
        return None


def test_c_a_retry_of_an_older_failure_never_touches_a_newer_recording_in_the_store(
    monkeypatch, tmp_path
):
    """The retry of a failed recording W carries W's own identity and leaves
    the newest recording A alone.

    `retry_last_transcription` resubmits W's retained bytes, and the job
    used to take its recording id from the store's slot at registration --
    the newest recording A. The retry's unkeyed transcribing mark then
    relabelled A's slot, and its completion, keyed by A's id, matched and
    deleted A's audio and state (`keep_after_success` off) although A never
    completed under its own name (the wave-14 concurrency lens, on the real
    store). The retry also used to stop A, because A held the overlay's
    token, which diverted A to history only (review round 2, 2026-10-17);
    A is another recording's job and keeps running, and the retry queues
    behind it. A's state is its own: transcribing while it runs, completed
    -- and its audio deleted -- by its own job.
    """
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    recordings = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    release = threading.Event()
    entered = threading.Event()
    _ScriptedCapture.instances = []
    _ScriptedCapture.queue = [_sine_wav(0.30), _sine_wav(0.30)]
    monkeypatch.setattr("stt_app.controller.AudioCapture", _ScriptedCapture)
    transcriber = _FailHoldSucceedTranscriber(release, entered)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
        concurrent_transcription_mode=CONCURRENT_TRANSCRIPTION_MODE_INSERT,
    )
    assert settings.save_last_wav is False
    overlay = FakeOverlay()
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        history_store=history_store,
        last_recording_store=recordings,
        overlay=overlay,
        text_inserter=FakeTextInserter(),
    )
    try:
        # W fails at once and is retained for Retry under its own id.
        controller.toggle_recording()
        controller.toggle_recording()
        _pump_until(app, lambda: bool(controller._last_failed_wav_bytes))
        w_state = recordings.load()
        assert w_state is not None and w_state.status == "failed"
        w_id = w_state.recording_id
        assert controller._last_failed_recording_id == w_id

        # A, a newer recording, is transcribing when Retry is pressed.
        controller.toggle_recording()
        controller.toggle_recording()
        assert entered.wait(timeout=8.0), "A's worker never started"
        token_a = controller._active_request_token
        a_state = recordings.load()
        assert a_state is not None and a_state.status == "transcribing"
        a_id = a_state.recording_id
        assert a_id != w_id

        assert controller.retry_last_transcription() is True

        token_retry = controller._active_request_token
        assert token_retry != token_a
        retry_job = controller._jobs[token_retry]
        assert retry_job.source_recording_id == w_id
        assert controller._jobs[token_a].aborting is False
        # The retry's own transcribing mark, keyed by W, left A's slot alone.
        after_retry = recordings.load()
        assert after_retry is not None
        assert (after_retry.recording_id, after_retry.status) == (
            a_id,
            "transcribing",
        )

        release.set()
        _pump_until(
            app,
            lambda: (
                token_a not in controller._jobs and token_retry not in controller._jobs
            ),
        )

        assert transcriber.calls == 3
        assert overlay.states[-1] == ("Done", "retry of W succeeded.")
        # A completed under its own name, which deletes its audio; the retry's
        # completion, keyed by W, found the slot gone (or A's) and left it.
        assert recordings.load() is None
        assert not recordings.audio_path.is_file()
        assert [entry.text for entry in history_store.load()] == [
            "transcript A.",
            "retry of W succeeded.",
        ]
    finally:
        release.set()
        controller.shutdown()
    _ = app


class _ScriptedStepTranscriber:
    """Each `transcribe_batch` call runs the next `(entered, release, outcome)`
    step: it sets `entered`, waits for `release`, then raises the outcome if
    it is an exception and returns it otherwise. `set_cancel_check` is a
    no-op, as every remote provider's is."""

    def __init__(self, steps):
        self._steps = list(steps)
        self.calls = 0

    def transcribe_batch(self, _audio_source):
        entered, release, outcome = self._steps[self.calls]
        self.calls += 1
        entered.set()
        assert release.wait(timeout=8.0), "the step was never released"
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def set_cancel_check(self, _check):
        return None

    def set_language_mode(self, _mode):
        return None

    def set_progress_callback(self, _callback):
        return None

    def close(self):
        return None


def _released() -> threading.Event:
    event = threading.Event()
    event.set()
    return event


def test_w15_a_queued_failures_audio_survives_the_next_dictations_success(
    monkeypatch, tmp_path
):
    """Q fails in the background while X, recorded meanwhile, is queued
    behind it; X succeeds. Q's bytes are then the only copy of Q -- the
    store keeps one managed file, X's save replaced Q's, and X's completion
    cleared X's own -- and the tray had promised "use Retry to try again".
    Measured before the fix: `_last_failed_wav_bytes == b""` after X's
    success and Retry answering "No failed transcription to retry"."""
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    recordings = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    settings_store = FakeSettingsStore(
        AppSettings(
            hotkey=FALLBACK_HOTKEY,
            model_size="small",
            keep_transcript_in_clipboard=False,
            concurrent_transcription_mode=CONCURRENT_TRANSCRIPTION_MODE_INSERT,
        )
    )
    entered_q, release_q = threading.Event(), threading.Event()
    entered_x, release_x = threading.Event(), threading.Event()
    transcriber = _ScriptedStepTranscriber(
        [
            (entered_q, release_q, RuntimeError("Q failed")),
            (entered_x, release_x, "X succeeded."),
            (threading.Event(), _released(), "retry of Q succeeded."),
        ]
    )
    q_wav, x_wav = _sine_wav(0.30), _sine_wav(0.25)
    _ScriptedCapture.instances = []
    _ScriptedCapture.queue = [q_wav, x_wav]
    monkeypatch.setattr("stt_app.controller.AudioCapture", _ScriptedCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    overlay = FakeOverlay()
    controller, app = make_controller(
        settings_store=settings_store,
        history_store=history_store,
        last_recording_store=recordings,
        overlay=overlay,
        text_inserter=FakeTextInserter(),
    )
    reports: list[str] = []
    controller.background_transcription_failed.connect(reports.append)
    managed = tmp_path / "last_recording.wav"
    try:
        controller.toggle_recording()
        controller.toggle_recording()
        assert entered_q.wait(timeout=8.0), "Q never started"
        q_state = recordings.load()
        assert q_state is not None and q_state.status == "transcribing"
        q_id = q_state.recording_id
        assert managed.read_bytes() == q_wav

        controller.toggle_recording()
        controller.toggle_recording()
        x_state = recordings.load()
        assert x_state is not None and x_state.recording_id != q_id
        assert managed.read_bytes() == x_wav, "X's save replaced Q's file"

        release_q.set()
        _pump_until(app, lambda: controller._last_failed_recording_id == q_id)
        assert controller._last_failed_wav_bytes == q_wav
        assert len(reports) == 1 and "use Retry" in reports[0], reports

        assert entered_x.wait(timeout=8.0), "X never started"
        release_x.set()
        _pump_until(app, lambda: overlay.state == "Done")
        assert [e.text for e in history_store.load()] == ["X succeeded."]
        assert recordings.load() is None and not managed.exists()

        assert controller._last_failed_wav_bytes == q_wav, (
            "X's success discarded Q's only copy"
        )
        assert controller._last_failed_recording_id == q_id
        assert controller.retry_last_transcription() is True
        assert (
            controller._jobs[controller._active_request_token].source_recording_id
            == q_id
        )
        _pump_until(
            app,
            lambda: (
                [e.text for e in history_store.load()]
                == ["X succeeded.", "retry of Q succeeded."]
            ),
        )
        assert overlay.states[-1] == ("Done", "retry of Q succeeded.")
        assert controller._last_failed_wav_bytes == b""
        assert transcriber.calls == 3
    finally:
        release_q.set()
        release_x.set()
        controller.shutdown()
    _ = app


class _StoreWhoseSaveRaisesOnce(LastRecordingStore):
    """The real store refusing one write, as a full disk or a locked file
    does: what it holds stays as it was."""

    def __init__(self, *args, refuse: bytes, **kwargs):
        super().__init__(*args, **kwargs)
        self._refuse = bytes(refuse)
        self.refused = 0

    def save_recording(self, wav_bytes, *, keep_after_success, language_mode=""):
        if bytes(wav_bytes) == self._refuse and not self.refused:
            self.refused += 1
            raise OSError("disk full")
        return super().save_recording(
            wav_bytes,
            keep_after_success=keep_after_success,
            language_mode=language_mode,
        )


def test_w16_a_retry_after_a_refused_save_spares_the_recording_the_store_holds(
    monkeypatch, tmp_path
):
    """A streaming stop whose `save_recording` raises leaves the store holding
    the previous recording. The finalize took that recording's id from the
    slot, its failure kept the session's audio under it, and the retry's
    success then completed -- with `save_last_wav` off, deleted -- a
    recording the user never asked about (the wave-16 concurrency lens)."""
    audio_path = tmp_path / "last_recording.wav"
    store = _StoreWhoseSaveRaisesOnce(
        audio_path=audio_path,
        state_path=tmp_path / "last_recording.json",
        refuse=b"RIFF",
    )
    previous = store.save_recording(b"previous recording", keep_after_success=False)
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
        keep_transcript_in_clipboard=False,
    )
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    transcriber = FakeStreamingTranscriber(stop_raises=RuntimeError("finalize failed"))
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    overlay = FakeOverlay()
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        history_store=history_store,
        last_recording_store=store,
        overlay=overlay,
        text_inserter=FakeTextInserter(),
    )
    try:
        controller.start_recording()
        FakeCapture.instances[-1].chunk_callback(b"data")
        controller.toggle_recording()
        _pump_until(app, lambda: overlay.state == "Error")

        assert store.refused == 1
        state = store.load()
        assert state is not None and state.recording_id == previous.recording_id
        assert state.status == "captured", "the finalize relabelled it"
        assert controller._last_failed_wav_bytes == b"RIFF"
        assert controller._last_failed_recording_id == ""

        assert controller.retry_last_transcription() is True
        _pump_until(app, lambda: overlay.state == "Done")

        state = store.load()
        assert state is not None and state.recording_id == previous.recording_id
        assert state.status == "captured"
        assert audio_path.read_bytes() == b"previous recording"
        # The rescued partial and the retry's transcript, neither naming
        # the previous recording as its audio.
        assert [(e.text, e.source_recording_id) for e in history_store.load()] == [
            ("stream", ""),
            ("batch", ""),
        ]
    finally:
        controller.shutdown()
    _ = app


_COHERE = "cohere-transcribe-03-2026"
_GRANITE = "granite-speech-5.0-2b"
_NEMOTRON_MODEL = "nemotron-3.5-asr-streaming-0.6b-int4"


@pytest.mark.parametrize(
    ("model_size", "policy", "measured", "reloads"),
    [
        # A pinned device is the user's own decision, so a benchmark result
        # arriving for that model must not close the runtime it pinned.
        (_COHERE, "cpu", {_COHERE: "dml"}, False),
        (_COHERE, "gpu", {_COHERE: "cpu"}, False),
        (_COHERE, "webgpu", {_COHERE: "cpu"}, False),
        (_NEMOTRON_MODEL, "cpu", {_NEMOTRON_MODEL: "dml"}, False),
        (_NEMOTRON_MODEL, "dml", {_NEMOTRON_MODEL: "cpu"}, False),
        # Under `auto` the same result really does change the order the model
        # loads in, so it has to.
        (_COHERE, "auto", {_COHERE: "cpu"}, True),
        (_NEMOTRON_MODEL, "auto", {_NEMOTRON_MODEL: "cpu"}, True),
    ],
    ids=lambda value: value if isinstance(value, str) else str(value),
)
def test_a_measured_device_reloads_only_under_the_auto_policy(
    model_size, policy, measured, reloads
):
    """The identity holds what the constructor receives, and a pinned policy
    makes `preferred_onnx_device` answer "" -- so the two never disagree about
    whether the loaded runtime is still the right one."""
    settings = replace(
        _RUNTIME_BASE_SETTINGS, model_size=model_size, local_onnx_device=policy
    )
    saved = replace(settings, onnx_auto_preferred_devices=measured)
    assert saved != settings

    controller, app, preloads, closed, cached = _controller_with_loaded_model(settings)
    controller._settings_store._settings = saved
    controller.on_settings_changed()

    _assert_reload_outcome(
        controller, reloads, preloads=preloads, closed=closed, cached=cached
    )
    controller.shutdown()
    _ = app


def test_the_measured_map_growing_only_reloads_when_the_selected_model_moves():
    """The map is written one benchmark run at a time, so the realistic input
    is not "empty, then one entry" -- the table above covers that -- but a map
    that already holds a device for the selected model and gains one for
    another. Reading the whole map rather than the selected model's entry would
    reload a multi-gigabyte runtime on every run that measures anything."""
    settings = replace(
        _RUNTIME_BASE_SETTINGS,
        model_size=_COHERE,
        onnx_auto_preferred_devices={_COHERE: "cpu"},
    )

    # Another model's result lands in the same map.
    controller, app, preloads, closed, cached = _controller_with_loaded_model(settings)
    controller._settings_store._settings = replace(
        settings, onnx_auto_preferred_devices={_COHERE: "cpu", _GRANITE: "dml"}
    )
    controller.on_settings_changed()

    assert closed == []
    assert preloads == []
    controller.shutdown()

    # The selected model's own entry changing is the one case that must.
    controller, _app, preloads, closed, cached = _controller_with_loaded_model(settings)
    controller._settings_store._settings = replace(
        settings, onnx_auto_preferred_devices={_COHERE: "dml", _GRANITE: "dml"}
    )
    controller.on_settings_changed()

    assert closed == [cached]
    assert preloads == [True]
    controller.shutdown()
    _ = app


def test_a_key_command_counts_as_a_custom_endpoint_key():
    """With a key command set, the engine can run without a stored key, so the
    identity says it has one either way."""
    controller, app, _preloads, _closed, _cached = _controller_with_loaded_model(
        replace(_RUNTIME_BASE_SETTINGS, engine="custom")
    )
    no_key = replace(_RUNTIME_BASE_SETTINGS, engine="custom", has_custom_key=False)
    command = replace(no_key, custom_key_command="token-helper --print")

    assert controller._transcriber_identity(no_key).has_api_key is False
    assert controller._transcriber_identity(command).has_api_key is True
    assert (
        controller._selected_model_name(replace(command, custom_model="whisper-1"))
        == "whisper-1"
    )
    controller.shutdown()
    _ = app
