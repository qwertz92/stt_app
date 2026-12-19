"""Additional controller coverage tests — shutdown, start_recording edge cases,
transcription_worker error branches, streaming abort, focus poll."""

from __future__ import annotations

import concurrent.futures
import io
import json
import logging
import os
import threading
import time
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from conftest import (
    FakeCapture,
    FakeCaptureFails,
    FakeHotkeyManager,
    FakeLastRecordingStore,
    FakeOverlay,
    FakeSettingsStore,
    FakeStreamingTranscriber,
    FakeTextInserter,
    FakeWindowFocusHelper,
    ImmediateExecutor,
)
from conftest import (
    make_controller as _make_controller,
)

# The real Deepgram provider's fake socket, so the preconnect flush can be
# exercised against the provider's real 32-chunk send-queue bound rather
# than against a stand-in with no bound at all.
from test_deepgram_provider import (
    _SHORT_GAP_CAP_ERROR,
    _a_short_gap_after_the_first_block,
    _FakeABNF,
    _FakeWebSocketApp,
    _FakeWebSocketModule,
)

from stt_app import clipboard_copy, persistence
from stt_app import controller as controller_module
from stt_app.audio_capture import AudioCaptureError
from stt_app.config import (
    AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS,
    AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS,
    DEFAULT_ENGINE,
    DEFAULT_HISTORY_MAX_ITEMS,
    DEFAULT_MODEL_SIZE,
    FALLBACK_HOTKEY,
    OVERLAY_ERROR_ACTION_INSERT,
    OVERLAY_ERROR_ACTION_NONE,
    RECORDINGS_MAX_COUNT_UNLIMITED,
    STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S,
)
from stt_app.last_recording_store import LastRecordingStore
from stt_app.persistence import backup_path
from stt_app.settings_store import AppSettings, SettingsStore
from stt_app.transcriber._pcm_audio import pcm16_wav_bytes
from stt_app.transcriber.base import TranscriptionCanceled, TranscriptionError
from stt_app.transcript_history import (
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
    failure_reason,
)
from stt_app.unfinished_recordings import UnfinishedRecordingStore


class _NotAnException(BaseException):
    """A `BaseException` that is not an `Exception`, like `KeyboardInterrupt`.

    The whole family of defects in this area is "the guard is one class too
    narrow", so these tests need a class the narrow guard misses. Using
    `KeyboardInterrupt` itself invites pytest and the terminal to treat the
    run as interrupted.
    """


# ---------------------------------------------------------------------------
# Shutdown tests
# ---------------------------------------------------------------------------


def test_shutdown_stops_active_audio_capture():
    controller, app = _make_controller()
    fake_capture = FakeCapture()
    controller._audio_capture = fake_capture
    controller.shutdown()
    assert fake_capture.stopped is True
    assert controller._audio_capture is None
    _ = app


def test_shutdown_aborts_active_stream_transcriber_without_waiting_for_finalize():
    """Shutdown runs on the Qt main thread, and stop_stream() joins the worker
    with no timeout while it runs the final transcription. Quitting mid
    dictation froze the UI for the length of that pass, and the result is
    discarded here anyway."""
    controller, app = _make_controller()
    transcriber = FakeStreamingTranscriber()
    controller._active_stream_transcriber = transcriber
    controller._active_stream_settings = AppSettings()
    controller.shutdown()
    assert transcriber.aborted is True
    assert transcriber.stopped is False
    assert controller._active_stream_transcriber is None
    _ = app


def test_quit_does_not_forward_a_new_microphone_frame_during_cleanup(monkeypatch):
    controller, app = _make_controller()
    transcriber = FakeStreamingTranscriber()
    controller._audio_capture = FakeCapture()
    controller._active_stream_transcriber = transcriber
    controller._on_stream_audio_chunk(b"before quit")

    def settle_clipboard():
        controller._on_stream_audio_chunk(b"after quit")

    monkeypatch.setattr(
        controller, "_flush_pending_clipboard_restore", settle_clipboard
    )
    controller.shutdown()

    assert transcriber.chunks == [b"before quit"]
    assert transcriber.aborted
    _ = app


def test_shutdown_cancels_preload_future():
    controller, app = _make_controller()
    mock_future = MagicMock()
    controller._preload_future = mock_future
    controller.shutdown()
    mock_future.cancel.assert_called_once()
    _ = app


def test_recording_prune_leaves_unmanaged_wav_files_untouched(tmp_path):
    controller, app = _make_controller()
    managed_old = tmp_path / "recording_20260711_100000_000001.wav"
    managed_new = tmp_path / "recording_20260711_100001_000002.wav"
    unrelated = tmp_path / "family-interview.wav"
    for path in (managed_old, managed_new, unrelated):
        path.write_bytes(b"audio")
    os.utime(managed_old, (1, 1))
    os.utime(unrelated, (2, 2))
    os.utime(managed_new, (3, 3))

    controller._prune_recordings(str(tmp_path), keep_count=1)

    assert unrelated.exists()
    assert not managed_old.exists()
    assert managed_new.exists()
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("label", "keep_count"),
    [
        ("0 is the user's 'keep every recording'", RECORDINGS_MAX_COUNT_UNLIMITED),
        ("a negative count keeps the audio rather than deleting it", -1),
    ],
)
def test_recording_prune_keeps_everything_when_the_count_is_unlimited(
    tmp_path, label, keep_count
):
    """0 must delete nothing at all.

    The old clamp was `max(1, int(keep_count or 1))`, so 0 meant "keep exactly
    one" -- the most destructive value in the range -- and every archived
    recording but the newest was deleted on the next stop.
    """
    controller, app = _make_controller()
    managed = [
        tmp_path / f"recording_2026071{index}_100000_00000{index}.wav"
        for index in range(1, 5)
    ]
    for index, path in enumerate(managed, start=1):
        path.write_bytes(b"audio")
        os.utime(path, (index, index))

    controller._prune_recordings(str(tmp_path), keep_count=keep_count)

    assert all(path.exists() for path in managed), label
    controller.shutdown()
    _ = app


def test_shutdown_defers_cached_runtime_close_until_worker_exits(monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    class BlockingTranscriber:
        def __init__(self):
            self.closed = False

        def set_progress_callback(self, _callback):
            return None

        def set_cancel_check(self, _callback):
            return None

        def transcribe_batch(self, _wav):
            entered.set()
            assert release.wait(timeout=2.0)
            return "late result"

        def close(self):
            self.closed = True

    transcriber = BlockingTranscriber()
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller()
    controller._submit_batch_transcription(b"RIFF", controller.settings)
    job = next(iter(controller._jobs.values()))
    assert entered.wait(timeout=2.0)

    states_before_shutdown = list(controller._overlay.states)
    controller.shutdown()

    assert transcriber.closed is False
    release.set()
    job.future.result(timeout=2.0)
    assert transcriber.closed is True
    # The worker finishes after shutdown but does not emit a terminal UI update.
    assert controller._overlay.states == states_before_shutdown
    _ = app


def test_overlapping_runtime_uses_isolated_instance_without_closing_shared(
    monkeypatch,
):
    entered = threading.Event()
    release = threading.Event()

    class BlockingTranscriber:
        def __init__(self, *, blocking: bool):
            self.blocking = blocking
            self.closed = False

        def set_progress_callback(self, _callback):
            return None

        def set_cancel_check(self, _callback):
            return None

        def transcribe_batch(self, _wav):
            if self.blocking:
                entered.set()
                assert release.wait(timeout=2.0)
            return "done"

        def close(self):
            self.closed = True

    created = []

    def create(_settings, **_kwargs):
        transcriber = BlockingTranscriber(blocking=not created)
        created.append(transcriber)
        return transcriber

    monkeypatch.setattr("stt_app.controller.create_transcriber", create)
    controller, app = _make_controller()
    controller._submit_batch_transcription(b"RIFF", controller.settings)
    job = next(iter(controller._jobs.values()))
    assert entered.wait(timeout=2.0)

    controller.cancel_current_action()
    assert controller._active_request_token is None
    controller._settings_store._settings = replace(
        controller.settings, model_size="large-v3"
    )
    controller.reload_settings(re_register_hotkey=False)
    isolated_lease = controller._acquire_transcriber_runtime(controller.settings)

    assert len(created) == 2
    assert isolated_lease.transcriber is created[1]
    assert created[0].closed is False
    isolated_lease.release()
    assert created[1].closed is True
    assert created[0].closed is False

    release.set()
    job.future.result(timeout=2.0)
    assert created[0].closed is True
    controller.shutdown()
    _ = app


def test_preload_runtime_waits_off_thread_for_shared_cache(monkeypatch):
    class CachedTranscriber:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    transcriber = CachedTranscriber()
    create_calls = []

    def create(_settings, **_kwargs):
        create_calls.append(True)
        return transcriber

    monkeypatch.setattr("stt_app.controller.create_transcriber", create)
    controller, app = _make_controller()
    shared_lease = controller._acquire_transcriber_runtime(controller.settings)
    attempting = threading.Event()
    acquired = threading.Event()
    finished = threading.Event()

    def acquire_preload_lease():
        attempting.set()
        preload_lease = controller._acquire_transcriber_runtime(
            controller.settings,
            allow_isolated=False,
        )
        acquired.set()
        preload_lease.release()
        finished.set()

    thread = threading.Thread(target=acquire_preload_lease)
    thread.start()
    assert attempting.wait(timeout=2.0)
    assert acquired.is_set() is False

    shared_lease.release()

    assert acquired.wait(timeout=2.0)
    assert finished.wait(timeout=2.0)
    thread.join(timeout=2.0)
    assert create_calls == [True]
    assert transcriber.closed is False
    controller.shutdown()
    assert transcriber.closed is True
    _ = app


def test_worker_terminal_signal_follows_cleanup_and_deferred_close(monkeypatch):
    cleanup_state = {
        "cancel": object(),
        "progress": object(),
        "closed": False,
    }

    class CleanupTranscriber:
        def set_cancel_check(self, callback):
            cleanup_state["cancel"] = callback

        def set_progress_callback(self, callback):
            cleanup_state["progress"] = callback

        def transcribe_batch(self, _wav):
            controller._reset_transcriber_cache()
            return "done"

        def close(self):
            cleanup_state["closed"] = True

    transcriber = CleanupTranscriber()
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller()
    settings = controller.settings
    job = controller._register_transcription_job(1, settings, "batch")
    observed = []
    controller.transcription_ready.connect(
        lambda _token, _text: observed.append(dict(cleanup_state))
    )

    controller._transcribe_worker(1, b"RIFF", settings, job)

    assert observed == [
        {
            "cancel": None,
            "progress": None,
            "closed": True,
        }
    ]
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# start_recording edge cases
# ---------------------------------------------------------------------------


def test_start_recording_rejects_streaming_for_remote_engine():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="groq", mode="streaming")
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller.start_recording()
    assert overlay.states[-1][0] == "Error"
    assert "Streaming" in overlay.states[-1][1] or "streaming" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "model_size",
    ["cohere-transcribe-03-2026", "parakeet-tdt-0.6b-v3", "fluid-speech-pro"],
)
def test_start_recording_rejects_streaming_for_batch_only_local_model(
    monkeypatch, model_size
):
    """The refusal must name the *model*, and must not contradict itself.

    Only the ONNX/WebGPU models took the local branch, so Parakeet and Fluid Speech Pro
    -- batch-only through a different runtime -- fell into the remote branch
    and were told to "use local" while the local engine was already selected.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        mode="streaming",
        model_size=model_size,
    )
    overlay = FakeOverlay()
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("batch-only model should be rejected before creation")
        ),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    controller.start_recording()

    assert overlay.states[-1][0] == "Error"
    detail = overlay.states[-1][1]
    # By the name the pickers show, not the raw settings id.
    from stt_app.settings_dialog_helpers import local_model_short_label

    assert local_model_short_label(model_size) in detail
    assert model_size not in detail
    assert "mode to batch" in detail.lower()
    # It must not tell a local user to "use local".
    assert "selected provider" not in detail
    controller.shutdown()
    _ = app


def test_start_recording_rejects_streaming_for_a_batch_only_provider():
    """The other branch still has to talk about the provider, not a model."""
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="openai",
        mode="streaming",
        has_openai_key=True,
    )
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    controller.start_recording()

    assert overlay.states[-1][0] == "Error"
    detail = overlay.states[-1][1]
    # Named as the engine picker names it, with where to change it.
    assert "OpenAI" in detail
    assert "selected provider" not in detail
    assert "Settings > Transcription" in detail
    controller.shutdown()
    _ = app


def test_start_recording_temporarily_reveals_non_pinned_overlay(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        mode="batch",
        overlay_always_on_top=False,
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    controller.start_recording()

    assert overlay.reveal_calls == 1
    controller.shutdown()
    _ = app


def test_start_recording_reasserts_pinned_overlay_foreground(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        mode="batch",
        overlay_always_on_top=True,
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    controller.start_recording()

    assert overlay.reveal_calls == 1
    controller.shutdown()
    _ = app


class _RunningFuture:
    def done(self):
        return False


def test_start_recording_keeps_selected_model_while_preloading(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        mode="batch",
        model_size="large-v3-turbo",
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller._preload_future = _RunningFuture()
    controller._preload_target_key = controller._model_preload_key(settings)

    controller.start_recording()

    assert controller._audio_capture is not None
    assert controller._active_batch_settings is not None
    assert controller._active_batch_settings.model_size == "large-v3-turbo"
    assert overlay.states[-1][0] == "Listening"
    assert "transcription will wait" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_set_overlay_always_on_top_persists_setting():
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        overlay_always_on_top=True,
    )
    store = FakeSettingsStore(settings)
    controller, app = _make_controller(settings_store=store)

    controller.set_overlay_always_on_top(False)

    assert controller.settings.overlay_always_on_top is False
    assert store.saved is not None
    assert store.saved.overlay_always_on_top is False
    controller.shutdown()
    _ = app


def test_start_recording_preload_never_requires_fallback(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        mode="batch",
        model_size="large-v3-turbo",
    )
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller._preload_future = _RunningFuture()
    controller._preload_target_key = controller._model_preload_key(settings)

    controller.start_recording()

    assert controller._audio_capture is not None
    assert controller._active_batch_settings.model_size == "large-v3-turbo"
    assert "fallback" not in overlay.states[-1][1].lower()
    controller.shutdown()
    _ = app


def test_start_recording_remote_not_blocked_by_stale_local_preload(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="groq",
        mode="batch",
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller._preload_future = _RunningFuture()

    controller.start_recording()

    assert controller._audio_capture is not None
    assert overlay.states[-1][0] == "Listening"
    controller.shutdown()
    _ = app


def test_start_recording_waits_to_invite_speech_until_capture_started(monkeypatch):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    states_at_capture_start: list[tuple[str, str]] = []

    class StateAwareCapture(FakeCapture):
        def start(self):
            states_at_capture_start.append(overlay.states[-1])
            super().start()

    monkeypatch.setattr("stt_app.controller.AudioCapture", StateAwareCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    controller.start_recording()

    # The compact geometry is asserted before and after the event drain, then
    # once more for the ready-to-speak detail after capture.start() succeeds.
    assert overlay.compact_calls == 3
    assert states_at_capture_start == [
        (
            "Listening",
            "Starting dictation. Please wait for the 'Speak now' message.",
        )
    ]
    assert overlay.states[0][0] == "Listening"
    assert overlay.state_kwargs[0].get("compact") is True
    # Not green yet: the owner saw the Listening colour while nothing was
    # recorded (2026-10-09), so the wait is painted as "Starting".
    assert overlay.state_kwargs[0].get("starting") is True
    speak_now = overlay.states.index(
        ("Listening", "Speak now. Press hotkey again to stop.")
    )
    assert not overlay.state_kwargs[speak_now].get("starting")
    assert [state for state in overlay.states if state[0] == "Listening"] == [
        (
            "Listening",
            "Starting dictation. Please wait for the 'Speak now' message.",
        ),
        ("Listening", "Speak now. Press hotkey again to stop."),
    ]
    controller.shutdown()
    _ = app


def test_start_streaming_waits_to_invite_speech_until_capture_started(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: FakeStreamingTranscriber(),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    controller.start_recording()
    # The handshake runs off the Qt thread, so the invitation to speak
    # arrives through a queued signal. Asserting synchronously passed only
    # because this fake connects instantly; a 5 ms delay was enough to make
    # it flake, and every real remote provider takes far longer.
    deadline = time.monotonic() + 10.0
    while (
        time.monotonic() < deadline
        and len([state for state in overlay.states if state[0] == "Listening"]) < 2
    ):
        app.processEvents()
        time.sleep(0.01)

    listening = [state for state in overlay.states if state[0] == "Listening"]
    assert listening[0] == (
        "Listening",
        "Starting dictation. Please wait for the 'Speak now' message.",
    )
    # A local engine connects to nothing, so it reaches the live message; a
    # remote one shows the connecting message first. Both are valid here.
    assert listening[-1][1] in {
        "Streaming active. Speak now, press hotkey to finalize.",
        "Connecting to the speech service. You can speak now.",
    }
    controller.shutdown()
    _ = app


def test_start_streaming_forwards_audio_delivered_inside_capture_start(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()

    class ImmediateCallbackCapture(FakeCapture):
        def start(self):
            super().start()
            assert self.chunk_callback is not None
            self.chunk_callback(b"first audio block")

    monkeypatch.setattr("stt_app.controller.AudioCapture", ImmediateCallbackCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    controller.start_recording()
    # Audio delivered from inside capture.start() is buffered while the
    # provider connects and handed over afterwards, so wait for the flush
    # instead of assuming the push already happened.
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not transcriber.chunks:
        app.processEvents()
        time.sleep(0.01)

    assert transcriber.chunks == [b"first audio block"]
    controller.shutdown()
    _ = app


def test_start_batch_recording_audio_capture_error(monkeypatch):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCaptureFails)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller.start_recording()
    assert overlay.states[-1][0] == "Error"
    assert "no mic" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_start_streaming_transcriber_error_shows_overlay_error(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    # The microphone opens before the handshake this test fails, so with the
    # real capture a runner without an audio device reported "Windows reports
    # no microphone at all" and the transcriber's error was never reached.
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)

    def fail_transcriber(_s, **kw):
        t = FakeStreamingTranscriber()

        def broken_start(on_partial=None, on_error=None):
            raise TranscriptionError("model not loaded")

        t.start_stream = broken_start
        return t

    monkeypatch.setattr("stt_app.controller.create_transcriber", fail_transcriber)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller.start_recording()
    # The handshake runs off the Qt thread now (a remote provider blocks for
    # seconds), so the failure arrives through a queued signal rather than
    # inline. Pump until it lands instead of asserting on the same call stack.
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and overlay.states[-1][0] != "Error":
        app.processEvents()
        time.sleep(0.01)

    assert overlay.states[-1][0] == "Error"
    assert "model not loaded" in overlay.states[-1][1]
    # And the failed start must not leave the microphone or the session behind.
    assert controller._audio_capture is None
    assert controller._streaming_recording is False
    controller.shutdown()
    _ = app


def _preloading_controller(monkeypatch, model_size="large-v3-turbo"):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        mode="batch",
        model_size=model_size,
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller._preload_future = _RunningFuture()
    controller._preload_target_key = controller._model_preload_key(settings)
    return controller, app, overlay, settings


def test_the_recording_message_names_the_preload_phase_it_is_actually_in(monkeypatch):
    """A preload downloads first and then loads. Both were reported as
    "still loading", which understated a multi-gigabyte fetch."""
    controller, app, overlay, _settings = _preloading_controller(monkeypatch)
    controller._preload_phase = (
        controller._preload_generation,
        controller_module._PRELOAD_PHASE_DOWNLOAD,
    )

    controller.start_recording()

    assert "is still downloading" in overlay.states[-1][1]
    assert "is still loading" not in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_the_recording_message_says_loading_once_the_download_is_done(monkeypatch):
    controller, app, overlay, _settings = _preloading_controller(monkeypatch)
    controller._preload_phase = (
        controller._preload_generation,
        controller_module._PRELOAD_PHASE_LOAD,
    )

    controller.start_recording()

    assert "is still loading" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_a_preload_that_is_only_loading_never_claims_to_be_downloading(monkeypatch):
    """The progress bar measures directory growth. During the load phase
    nothing grows, so a fully downloaded model printed a frozen
    "Downloading ... approx. 100%"."""
    controller, app, _overlay, _settings = _preloading_controller(monkeypatch)
    controller._preload_target_model = "large-v3-turbo"
    controller._preload_phase = (
        controller._preload_generation,
        controller_module._PRELOAD_PHASE_LOAD,
    )

    detail = controller._preload_progress_detail()

    assert "Loading 'large-v3-turbo' into memory." in detail
    assert "ownload" not in detail
    assert "%" not in detail
    controller.shutdown()
    _ = app


def test_preload_progress_uses_worker_bytes_and_never_goes_backwards(
    monkeypatch, tmp_path
):
    from stt_app.config import PINNED_MODEL_FILES, PinnedFile, PinnedModelFiles
    from stt_app.local_model_download import DownloadBytesSample
    from stt_app.transcriber.local_faster_whisper import download_destination_dir

    controller, app, _overlay, _settings = _preloading_controller(monkeypatch)
    model = "large-v3-turbo"
    controller._preload_target_model = model
    controller._settings.model_dir = str(tmp_path)
    controller._preload_phase = (
        controller._preload_generation,
        controller_module._PRELOAD_PHASE_DOWNLOAD,
    )
    destination = download_destination_dir(model, str(tmp_path))
    destination.mkdir(parents=True)
    (destination / "stale.ms-part").write_bytes(b"x" * 16)
    monkeypatch.setitem(
        PINNED_MODEL_FILES,
        model,
        PinnedModelFiles("test", {"weight": PinnedFile(16, "")}),
    )
    sample = None
    monkeypatch.setattr(controller, "preload_download_progress", lambda: sample)
    try:
        assert "(0%)" in controller._preload_progress_detail()
        for done, expected in ((0, 0), (12, 75), (4, 75), (15, 94), (16, 100)):
            sample = DownloadBytesSample(done, 16, time.monotonic(), done)
            assert f"({expected}%)" in controller._preload_progress_detail()
    finally:
        controller.shutdown()
        _ = app


def test_a_stale_phase_from_an_earlier_preload_is_ignored(monkeypatch):
    """Phases are generation-scoped: a worker retired by a newer preload must
    not describe what the current one is doing."""
    controller, app, _overlay, _settings = _preloading_controller(monkeypatch)
    controller._preload_phase = (
        controller._preload_generation - 1,
        controller_module._PRELOAD_PHASE_DOWNLOAD,
    )

    assert controller._current_preload_phase() == ""
    assert controller._preload_phase_word() == "loading"
    controller.shutdown()
    _ = app


def test_the_preload_worker_stamps_each_phase_as_it_reaches_it(monkeypatch):
    """The phase words are only honest if the worker actually stamps them.

    Every other test in this group sets ``_preload_phase`` by hand, so all of
    them would still pass if the worker stamped nothing at all.
    """
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    seen: list[str] = []

    def fake_download(_settings, _generation):
        seen.append(controller._current_preload_phase())

    class FakeLease:
        transcriber = None

        def release(self):
            return None

    def fake_acquire(_settings, allow_isolated=True):
        seen.append(controller._current_preload_phase())
        return FakeLease()

    monkeypatch.setattr(controller, "_download_model_for_preload", fake_download)
    monkeypatch.setattr(controller, "_acquire_transcriber_runtime", fake_acquire)

    controller._preload_model_worker(settings, generation, key)

    assert seen == [
        controller_module._PRELOAD_PHASE_DOWNLOAD,
        controller_module._PRELOAD_PHASE_LOAD,
    ]
    controller.shutdown()
    _ = app


def test_a_queued_preload_does_not_claim_to_be_downloading(monkeypatch):
    """One preload worker runs at a time, so a second one waits.

    Stamping DOWNLOAD at submit printed a frozen "Downloading ... approx.
    100%" for a model nothing was fetching yet -- exactly the message the user
    reported seeing for an already complete download.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        mode="batch",
        model_size="large-v3-turbo",
    )
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    submitted: list[tuple] = []

    class BlockedExecutor:
        def submit(self, *args, **kwargs):
            submitted.append(args)
            return _RunningFuture()

        def shutdown(self, *args, **kwargs):
            return None

    controller._preload_executor = BlockedExecutor()

    controller._start_local_model_preload()

    assert submitted
    assert (
        controller._current_preload_phase() == controller_module._PRELOAD_PHASE_QUEUED
    )
    assert controller._preload_phase_word() == "waiting for another model to finish"
    detail = controller._preload_progress_detail()
    assert "Waiting for the previous model" in detail
    assert "ownload" not in detail
    assert "%" not in detail
    controller.shutdown()
    _ = app


def test_a_download_canceled_during_a_preload_is_not_a_broken_model(monkeypatch):
    """A cancel from the download slot must not be recorded as a failure.

    The transcriber's own load path downloads through the single machine-wide
    slot, and the cancel check installed for the preload raises there.
    Reported as "could not be loaded", it was also *persisted* for that
    preload key, so the next dictation re-raised the stored failure instead of
    retrying.

    The raise has to come out of `preload_model()`, which is where the load
    path actually runs; an earlier version of this test threw from
    `_acquire_transcriber_runtime` instead and so never covered the branch
    that holds a lease.
    """
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    done: list[tuple[int, bool, str]] = []
    controller.model_preload_done.connect(
        lambda gen, ok, message: done.append((gen, ok, message))
    )
    released: list[bool] = []
    installed: list[object] = []

    class CanceledTranscriber:
        def set_cancel_check(self, cancel_check):
            installed.append(cancel_check)

        def preload_model(self):
            raise TranscriptionCanceled("Model download canceled.")

    class Lease:
        transcriber = CanceledTranscriber()

        def release(self):
            released.append(True)

    monkeypatch.setattr(
        controller, "_download_model_for_preload", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        controller, "_acquire_transcriber_runtime", lambda *_a, **_k: Lease()
    )

    controller._preload_model_worker(settings, generation, key)

    assert done and done[-1][1] is False
    assert "canceled" in done[-1][2].lower()
    assert "could not be loaded" not in done[-1][2]
    # Nothing persisted, so the next save retries instead of re-raising.
    with controller._preload_result_lock:
        assert controller._preload_results[key][1] is None
    # `None` is the success sentinel, and the cached key already matches this
    # snapshot, so without condemning the runtime a half-loaded model would be
    # reported as preloaded and never retried.
    with controller._transcriber_runtime_state_lock:
        assert controller._pending_transcriber_cache_reset is True
    # ...and the point of condemning it: the next save preloads again instead
    # of treating the canceled model as ready. One thing has to be arranged for
    # that: the executor future this helper leaves running must be finished, or
    # the "already being prepared" branch answers False first.
    #
    # Pinning `_transcriber_cache_key` was tried here and removed as dead. The
    # claim was that the final `cached_key != identity` comparison would
    # otherwise answer on its own, but that comparison is the *last* branch of
    # `_local_model_preload_needed`; both the failed-result branch and the
    # condemned-runtime branch above it return True first, so the comparison is
    # never reached either way.
    with controller._preload_result_lock:
        controller._preload_future = None
    assert controller._local_model_preload_needed(settings) is True
    assert released == [True]
    # Installed for the load, then cleared: the runtime is shared and cached
    # for the app's lifetime, so a leaked check would cancel the next job.
    assert len(installed) == 2 and installed[-1] is None
    controller.shutdown()
    _ = app


def test_a_cancel_that_surfaces_as_a_plain_error_still_condemns_the_runtime(
    monkeypatch,
):
    """Not every cancelled load raises `TranscriptionCanceled`.

    A load that fails for an ordinary reason while a cancel is pending -- a
    corrupt snapshot, a missing Node runtime, a process that will not spawn --
    lands in the `except Exception` arm, whose cancel branch returned from
    *above* the condemnation, while the `TranscriptionCanceled` arm above it
    and the `BaseException` arm below it both condemn unconditionally.

    (This docstring first named the Cohere/Granite child-kill as the case.
    Checked: that raises `TranscriptionCanceled`, which the arm above already
    handles, and it lives in `transcribe_batch` -- that runtime's
    `preload_model` is `_ensure_process()` with no cancel check at all.)

    The consequence is the one the `TranscriptionCanceled` arm's own comment
    describes: `None` is the *success* sentinel for
    `_local_model_preload_needed`, and the cached key already matches this
    settings snapshot, so a half-loaded runtime was reported as preloaded,
    left in the cache, and used by the next dictation.
    """
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    done: list[tuple[int, bool, str]] = []
    controller.model_preload_done.connect(
        lambda gen, ok, message: done.append((gen, ok, message))
    )
    released: list[bool] = []

    class KilledTranscriber:
        def set_cancel_check(self, cancel_check):
            pass

        def preload_model(self):
            # The cancel arrives *during* the load, which is the real
            # sequence. Marking the generation beforehand makes the worker's
            # own pre-acquire check return first, so this never runs and the
            # arm under test is never reached.
            controller._cancel_preload_generation(generation)
            raise RuntimeError("the model runner exited")

    class Lease:
        transcriber = KilledTranscriber()

        def release(self):
            released.append(True)

    monkeypatch.setattr(
        controller, "_download_model_for_preload", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        controller, "_acquire_transcriber_runtime", lambda *_a, **_k: Lease()
    )

    controller._preload_model_worker(settings, generation, key)

    assert done and done[-1][1] is False
    assert "canceled" in done[-1][2].lower(), done
    assert "could not be loaded" not in done[-1][2]
    with controller._preload_result_lock:
        assert controller._preload_results[key][1] is None
    with controller._transcriber_runtime_state_lock:
        assert controller._pending_transcriber_cache_reset is True, (
            "the half-loaded runtime stayed in the cache and was reported as "
            "preloaded, so the next dictation transcribed with it"
        )
    with controller._preload_result_lock:
        controller._preload_future = None
    assert controller._local_model_preload_needed(settings) is True
    assert released == [True]
    controller.shutdown()
    _ = app


def test_the_preload_download_can_be_canceled_from_the_overlay(monkeypatch):
    """Cancel must reach the transcriber's *own* download, not just ours.

    The overlay's Cancel kills the preload's download subprocess, but a model
    that looks cached (or whose preload download failed and was swallowed as a
    warning) is fetched from the transcriber's load path instead, which waits
    on the machine-wide slot. Without a cancel check that wait is interruptible
    only by process shutdown, so Cancel did nothing at all.
    """
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    seen: list[bool] = []

    class ProbingTranscriber:
        def __init__(self):
            self._cancel_check = None

        def set_cancel_check(self, cancel_check):
            self._cancel_check = cancel_check

        def preload_model(self):
            # Stands in for `run_coordinated_download(cancel_check=...)`.
            assert self._cancel_check is not None, "no cancel check was installed"
            seen.append(self._cancel_check())
            controller._cancel_preload_generation(generation)
            seen.append(self._cancel_check())

    transcriber = ProbingTranscriber()

    class Lease:
        def release(self):
            return None

    lease = Lease()
    lease.transcriber = transcriber
    monkeypatch.setattr(
        controller, "_download_model_for_preload", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        controller, "_acquire_transcriber_runtime", lambda *_a, **_k: lease
    )

    controller._preload_model_worker(settings, generation, key)

    assert seen == [False, True]
    assert transcriber._cancel_check is None
    controller.shutdown()
    _ = app


_HF_OFFLINE_TEXT = (
    "Cannot reach https://huggingface.co: offline mode is enabled; outgoing "
    "traffic has been disabled. To disable offline mode, set 'HF_HUB_OFFLINE=0'"
)


def _a_preload_whose_download_and_load_both_fail(monkeypatch):
    """No network: the preload's download fails (and is swallowed as a warning),
    then the load fails for the same reason. Returns what the overlay was told."""
    controller, app, overlay, settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    done: list[tuple[int, bool, str]] = []
    controller.model_preload_done.connect(
        lambda gen, ok, message: done.append((gen, ok, message))
    )

    def failing_download(*_a, **_k):
        raise RuntimeError(f"Model download failed for 'x': {_HF_OFFLINE_TEXT}")

    def failing_load(*_a, **_k):
        raise OSError(_HF_OFFLINE_TEXT)

    monkeypatch.setattr(controller, "_download_model_for_preload", failing_download)
    monkeypatch.setattr(controller, "_acquire_transcriber_runtime", failing_load)

    controller._preload_model_worker(settings, generation, key)
    return controller, app, overlay, settings, done


def test_a_failed_preload_shows_the_download_workers_source_reasons(monkeypatch):
    reason = "Hugging Face: offline. modelscope.cn: missing. modelscope.ai: timed out."
    # Exercise the actual subprocess failure path before the preload reports it.
    process = SimpleNamespace(
        poll=lambda: 1,
        wait=lambda **_kwargs: 1,
        _stt_error_log=io.StringIO(reason),
    )
    monkeypatch.setattr(
        controller_module, "start_model_download_process", lambda *_: process
    )
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    monkeypatch.setattr(
        "stt_app.local_runtime_support.unavailable_reason", lambda *_: None
    )
    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models", lambda *_: []
    )

    def failing_load(*_args, **_kwargs):
        raise OSError("no snapshot")

    monkeypatch.setattr(controller, "_acquire_transcriber_runtime", failing_load)
    done = []
    controller.model_preload_done.connect(lambda *args: done.append(args))
    generation = controller._preload_generation
    try:
        controller._preload_model_worker(
            settings, generation, controller._model_preload_key(settings)
        )
        assert done[-1][1] is False
        assert reason in done[-1][2]
    finally:
        controller.shutdown()
        _ = app


@pytest.mark.parametrize("after_resume", [False, True])
@pytest.mark.parametrize("cancel_requested_before_delivery", [False, True])
def test_a_source_canceling_its_request_is_still_a_preload_failure(
    monkeypatch, after_resume, cancel_requested_before_delivery
):
    controller, app, overlay, _settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    message = (
        "Hugging Face: request canceled by the gateway. "
        "modelscope.cn: timed out. modelscope.ai: timed out."
    )
    resume_failures = []
    monkeypatch.setattr(
        controller,
        "_on_resume_preload_failed",
        lambda text, *, session_active: resume_failures.append((text, session_active)),
    )
    if after_resume:
        controller._resume_preload_generation = generation
    if cancel_requested_before_delivery:
        controller._cancel_preload_generation(generation)

    try:
        controller._on_model_preload_done(generation, False, message)
        if after_resume:
            assert resume_failures == [(message, False)]
        else:
            assert overlay.states[-1] == ("Error", message)
    finally:
        controller.shutdown()
        _ = app


def test_quit_keeps_resumable_preload_bytes(monkeypatch, tmp_path):
    from stt_app.model_download_coordinator import (
        request_download_shutdown,
        reset_download_shutdown_for_tests,
    )
    from stt_app.transcriber.local_faster_whisper import download_destination_dir

    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    settings.model_dir = str(tmp_path)
    destination = download_destination_dir(settings.model_size, settings.model_dir)
    destination.mkdir(parents=True)
    partial = destination / "model.bin.ms-part"
    partial.write_bytes(b"resumable")

    def start(*_args):
        request_download_shutdown()
        controller._cancel_preload_generation(controller._preload_generation)
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(controller_module, "start_model_download_process", start)
    monkeypatch.setattr(
        controller_module, "terminate_model_download_process", lambda _: None
    )
    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models", lambda *_: []
    )
    monkeypatch.setattr(
        "stt_app.local_runtime_support.unavailable_reason", lambda *_: None
    )
    try:
        with pytest.raises(RuntimeError, match="Model download canceled"):
            controller._download_model_for_preload(settings)
        assert partial.read_bytes() == b"resumable"
    finally:
        reset_download_shutdown_for_tests()
        controller.shutdown()
        _ = app


def test_a_failed_preload_download_names_the_model_its_size_and_what_to_do(
    monkeypatch,
):
    controller, app, _overlay, _settings, done = (
        _a_preload_whose_download_and_load_both_fail(monkeypatch)
    )

    assert done[-1][1] is False
    message = done[-1][2]
    assert "Could not download large-v3-turbo (~1.62 GB)" in message
    assert "Connect to the internet" in message
    assert "Settings > Models" in message
    assert "Settings > Transcription" in message
    # Hugging Face's own wording and the docs path mean nothing to this user.
    assert "HF_HUB_OFFLINE" not in message
    assert "outgoing traffic" not in message
    assert "docs/" not in message
    controller.shutdown()
    _ = app


def test_the_first_dictation_after_a_failed_download_is_refused_with_that_text(
    monkeypatch,
):
    """Nothing is recorded, so nothing can be lost; the overlay says what the
    preload said."""
    controller, app, overlay, _settings, done = (
        _a_preload_whose_download_and_load_both_fail(monkeypatch)
    )

    capture_class = controller_module.AudioCapture
    before = len(capture_class.instances)

    controller.start_recording()

    assert overlay.states[-1][1] == done[-1][2]
    assert not any(c.started for c in capture_class.instances[before:])
    controller.shutdown()
    _ = app


def test_a_load_failure_without_a_failed_download_keeps_its_own_text(monkeypatch):
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    done: list[tuple[int, bool, str]] = []
    controller.model_preload_done.connect(
        lambda gen, ok, message: done.append((gen, ok, message))
    )
    monkeypatch.setattr(
        controller, "_download_model_for_preload", lambda *_a, **_k: None
    )

    def failing_load(*_a, **_k):
        raise OSError("corrupt snapshot")

    monkeypatch.setattr(controller, "_acquire_transcriber_runtime", failing_load)

    controller._preload_model_worker(settings, generation, key)

    assert "could not be loaded: corrupt snapshot" in done[-1][2]
    controller.shutdown()
    _ = app


def test_a_finished_preload_stops_describing_a_phase(monkeypatch):
    """`_current_preload_phase` promises "" when no preload is running.

    Leaving the last phase behind meant it kept answering "load" for the rest
    of the session, so any later reader would describe a preload that ended.
    """
    controller, app, _overlay, _settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    controller._preload_phase = (generation, controller_module._PRELOAD_PHASE_LOAD)
    assert controller._current_preload_phase() == controller_module._PRELOAD_PHASE_LOAD

    controller._on_model_preload_done(generation, True, "Model loaded: x")

    assert controller._current_preload_phase() == ""
    controller.shutdown()
    _ = app


def test_switching_to_a_remote_engine_stops_describing_a_phase(monkeypatch):
    """The second place that ends a preload without a completion signal.

    `on_settings_changed` cancels the running preload outright when the new
    engine is remote, so `_on_model_preload_done` never runs for it. Leaving
    the phase behind made `_preload_phase_word()` keep answering "downloading"
    for a fetch that had been canceled.
    """
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    controller._preload_phase = (
        controller._preload_generation,
        controller_module._PRELOAD_PHASE_DOWNLOAD,
    )
    assert controller._preload_phase_word() == "downloading"
    controller._settings_store._settings = replace(settings, engine="openai")

    controller.on_settings_changed()

    assert controller._current_preload_phase() == ""
    controller.shutdown()
    _ = app


def test_a_preload_never_hides_a_failed_hotkey_registration(monkeypatch):
    """`reload_settings` calls `show_idle_status` to reprint the hotkey.

    Gating the whole method on a running preload swallowed the four
    registration errors too -- the one thing a background model load must not
    hide, because the user's hotkey then silently does nothing.
    """
    controller, app, overlay, _settings = _preloading_controller(monkeypatch)
    controller._hotkey_registration_ok = False
    controller._hotkey_notice = "Ctrl+Alt+D is held by another program."

    controller.show_idle_status()

    assert overlay.states[-1][0] == "Error"
    assert "another program" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_a_running_preload_still_suppresses_the_plain_idle_line(monkeypatch):
    """The other half: with the hotkeys fine, the progress text stays."""
    controller, app, overlay, _settings = _preloading_controller(monkeypatch)
    controller._hotkey_registration_ok = True
    controller._cancel_hotkey_registration_ok = True
    controller._show_overlay_hotkey_registration_ok = True
    controller._repaste_hotkey_registration_ok = True

    controller.show_idle_status()

    assert overlay.states == []
    controller.shutdown()
    _ = app


def test_preload_progress_poll_skips_during_recording_start():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._preload_future = _RunningFuture()
    controller._recording_start_in_progress = True

    controller._on_preload_progress_poll()

    assert overlay.states == []
    controller.shutdown()
    _ = app


def test_start_streaming_audio_capture_error_stops_transcriber(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCaptureFails)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )

    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller.start_recording()
    assert transcriber.started is True
    # The abort waits for the provider handshake first and therefore runs on
    # its own thread -- it must not block the Qt thread for up to
    # STREAMING_CONNECT_JOIN_TIMEOUT_S. Asserting synchronously here passed
    # only by luck and failed intermittently in a full run.
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not transcriber.aborted:
        app.processEvents()
        time.sleep(0.01)
    assert transcriber.aborted is True  # cleaned up without blocking finalize path
    assert transcriber.stopped is False
    assert overlay.states[-1][0] == "Error"
    controller.shutdown()
    _ = app


def test_start_recording_waits_while_stream_finalize_is_in_progress(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    create_calls = {"count": 0}

    def fake_create(_settings, **_kw):
        create_calls["count"] += 1
        return FakeStreamingTranscriber()

    monkeypatch.setattr("stt_app.controller.create_transcriber", fake_create)

    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller._streaming_recording = True
    controller._audio_capture = None

    controller.start_recording()

    assert create_calls["count"] == 0
    assert overlay.states[-1][0] == "Processing"
    assert "finalizing" in overlay.states[-1][1].lower()
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# stop_recording edge cases
# ---------------------------------------------------------------------------


def test_stop_recording_no_audio_shows_error(monkeypatch):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    empty_capture = FakeCapture()
    empty_capture._wav_bytes = b""
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)

    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller._audio_capture = empty_capture
    controller._streaming_recording = False
    controller.stop_recording()
    assert overlay.states[-1][0] == "Error"
    assert "No audio captured" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def _expire_first_callback_watchdog(controller) -> None:
    """Run the first-callback watchdog to its hard limit: the first timeout
    only re-arms it for a stream that is not reported stopped (a fake
    capture has no `stream_is_active`, which counts as not stopped)."""
    controller._on_audio_callback_watchdog_timeout()
    if controller._audio_callback_watchdog_extended:
        assert controller._audio_callback_watchdog_timer.isActive()
        controller._on_audio_callback_watchdog_timeout()


def test_a_starved_first_callback_waits_for_the_hard_limit_instead_of_aborting(
    monkeypatch, caplog
):
    """Field report (slow corporate laptop at 100% CPU): a recording that
    had just started stopped on its own with a red error. The watchdog
    aborted 2 s after the start when no block had come -- but a stream
    PortAudio still runs is starved, not dead: its audio is buffered and
    arrives late. So the first timeout logs and re-arms for the hard limit,
    the recording and its overlay stay as they are, and a block that comes
    in the meantime settles it."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller.start_recording()
    capture = FakeCapture.instances[-1]
    capture.has_received_audio = False
    capture.stream_is_active = lambda: True
    listening = overlay.states[-1]

    with caplog.at_level(logging.WARNING, logger="test.controller"):
        controller._on_audio_callback_watchdog_timeout()

    assert capture.stopped is False
    assert controller._audio_capture is capture
    assert overlay.states[-1] == listening
    assert "audio_capture_callback_slow mode=batch" in caplog.text
    timer = controller._audio_callback_watchdog_timer
    assert timer.isActive()
    assert timer.interval() == (
        AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS
        - AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS
    )

    capture.has_received_audio = True  # the burst arrived
    controller._on_audio_callback_watchdog_timeout()

    assert capture.stopped is False
    assert controller._audio_capture is capture
    controller.shutdown()
    _ = app


def test_a_streaming_stop_without_any_audio_is_an_error_not_no_speech(monkeypatch):
    """Review F1: a streaming capture that delivered nothing by its stop --
    a starved callback whose burst did not come in time -- was finalized
    like any other, and the empty stream ended as "Done / No speech
    detected": a silent loss of everything said. Without audio there is
    nothing to finalize; the stop reports it as batch does."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    submitted: list[object] = []
    monkeypatch.setattr(
        controller, "_submit_stream_finalize", lambda **kw: submitted.append(kw)
    )
    controller.start_recording()
    connect_thread = controller._stream_connect_thread
    FakeCapture.instances[-1]._wav_bytes = b""

    controller.stop_recording()

    assert submitted == []
    assert overlay.states[-1][0] == "Error"
    assert "no audio" in overlay.states[-1][1].lower()
    connect_thread.join(timeout=3)
    assert not connect_thread.is_alive()
    assert transcriber.aborted is True
    controller.shutdown()
    _ = app


def test_blocks_a_streaming_stop_waits_for_reach_the_transcriber(monkeypatch):
    """Review F4: `stop_recording` cleared `_audio_capture` before
    `capture.stop()`, so the blocks the stop waits for -- the backlog of a
    starved callback thread -- were dropped by `_on_stream_audio_chunk`
    while the Qt thread sat waiting for them."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    transcriber = FakeStreamingTranscriber()

    class _DrainingCapture(FakeCapture):
        def stop(self, *, drain=True):
            self.chunk_callback(b"late block")
            return super().stop(drain=drain)

    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", _DrainingCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller(settings_store=FakeSettingsStore(settings))
    monkeypatch.setattr(controller, "_submit_stream_finalize", lambda **kw: None)
    controller.start_recording()

    controller.stop_recording()

    assert transcriber.chunks == [b"late block"]
    assert controller._stopping_capture is None
    controller.shutdown()
    _ = app


def _end_by_cancel(controller):
    controller.cancel_current_action()


def _end_by_abort(controller):
    controller._on_stream_abort_requested("Streaming aborted: test.", False)


def _end_by_shutdown(controller):
    controller.shutdown()


@pytest.mark.parametrize(
    ("mode", "end"),
    [
        ("batch", _end_by_cancel),
        ("streaming", _end_by_cancel),
        ("streaming", _end_by_abort),
        ("batch", _end_by_shutdown),
    ],
    ids=["batch cancel", "streaming cancel", "streaming abort", "shutdown"],
)
def test_only_the_users_stop_waits_for_a_starved_capture(monkeypatch, mode, end):
    """Review round 2 P3: the stop's backlog wait holds the Qt thread up to
    12 s. A cancel, an abort and a quit are not the user's stop: they keep
    what arrived (canceled recording, Retry slot, unfinished store) without
    waiting for it, and only `stop_recording` waits."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode=mode, model_size="small")
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: FakeStreamingTranscriber(),
    )
    controller, app = _make_controller(settings_store=FakeSettingsStore(settings))
    controller.start_recording()
    capture = FakeCapture.instances[-1]

    end(controller)

    assert capture.stop_calls == [{"drain": False}]
    controller.shutdown()
    _ = app


def test_the_users_stop_waits_for_a_starved_capture(monkeypatch):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(settings_store=FakeSettingsStore(settings))
    monkeypatch.setattr(
        controller, "_submit_batch_transcription", lambda *a, **kw: None
    )
    controller.start_recording()
    capture = FakeCapture.instances[-1]

    controller.stop_recording()

    assert capture.stop_calls == [{"drain": True}]
    controller.shutdown()
    _ = app


class _WaitingCapture(FakeCapture):
    """A capture whose stop will wait for a starved callback's backlog."""

    overlay = None

    def backlog_wait_expected(self):
        return True

    def stop(self, *, drain=True):
        overlay = _WaitingCapture.overlay
        if overlay is not None:
            self.overlay_at_stop = (list(overlay.states), overlay.paint_calls)
        return super().stop(drain=drain)


def _controller_after_a_stop(monkeypatch, capture_class, overlay=None):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", capture_class)
    monkeypatch.setattr("stt_app.controller.message_clock_ms", lambda: 5_000)
    kwargs = {"overlay": overlay} if overlay is not None else {}
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings), **kwargs
    )
    monkeypatch.setattr(
        controller, "_submit_batch_transcription", lambda *a, **kw: None
    )
    controller.start_recording()
    controller.stop_recording()
    return controller, app


def test_a_stop_that_will_wait_says_so_before_it_waits(monkeypatch):
    """Review round 2 P2: the backlog wait holds the Qt thread for seconds,
    and the overlay still said "Speak now" through it. The new state is
    painted before the wait, because nothing paints during it."""
    overlay = FakeOverlay()
    monkeypatch.setattr(_WaitingCapture, "overlay", overlay)
    controller, app = _controller_after_a_stop(monkeypatch, _WaitingCapture, overlay)

    states, paints = FakeCapture.instances[-1].overlay_at_stop
    assert states[-1] == ("Processing", "Collecting the microphone's delayed audio...")
    assert paints >= 1
    controller.shutdown()
    _ = app


def test_record_hotkey_presses_made_during_a_stop_wait_are_dropped(monkeypatch):
    """Review round 2 P2: WM_HOTKEY is handled on the Qt thread, so a press
    made while the stop waited was dispatched after it -- with the stop
    already over -- and started a recording nobody wanted. Its message
    time says it was made during the wait; a later press still starts."""
    controller, app = _controller_after_a_stop(monkeypatch, _WaitingCapture)
    captures = len(FakeCapture.instances)

    controller.toggle_recording_from_hotkey(4_990)

    assert len(FakeCapture.instances) == captures
    assert controller._audio_capture is None

    controller.toggle_recording_from_hotkey(5_010)

    assert controller._audio_capture is not None
    controller.shutdown()
    _ = app


def test_presses_during_the_stops_work_after_the_wait_are_dropped_too(monkeypatch):
    """Review round 3 F3: after the wait the stop still persists the WAV,
    saves the artifacts, scans for silence and submits the job on the Qt
    thread; a press made then was stamped after the mark and started a
    recording. The mark is taken when the whole stop has returned."""
    ticks = {"now": 5_000}
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", _WaitingCapture)
    monkeypatch.setattr("stt_app.controller.message_clock_ms", lambda: ticks["now"])
    controller, app = _make_controller(settings_store=FakeSettingsStore(settings))

    def _slow_submit(*_args, **_kwargs):
        ticks["now"] = 6_000  # the Qt thread is still busy with the stop

    monkeypatch.setattr(controller, "_submit_batch_transcription", _slow_submit)
    controller.start_recording()
    controller.stop_recording()

    controller.toggle_recording_from_hotkey(5_500)

    assert controller._audio_capture is None
    controller.shutdown()
    _ = app


def test_a_new_recording_retires_the_stop_wait_mark(monkeypatch):
    """Review round 3 F4: the mark was cleared only by a later hotkey press.
    Left behind by a recording started and stopped from the tray, the
    wrapping tick count would weeks later compare a fresh press as older
    and drop it. Any start retires it."""
    controller, app = _controller_after_a_stop(monkeypatch, _WaitingCapture)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller.start_recording()  # from the tray or the overlay
    controller.stop_recording()

    controller.toggle_recording_from_hotkey(4_990)

    assert controller._audio_capture is not None
    controller.shutdown()
    _ = app


def test_a_stop_that_did_not_wait_drops_no_hotkey_press(monkeypatch):
    """A press right behind an ordinary stop is a new dictation, as before."""
    controller, app = _controller_after_a_stop(monkeypatch, FakeCapture)

    controller.toggle_recording_from_hotkey(4_990)

    assert controller._audio_capture is not None
    controller.shutdown()
    _ = app


def test_a_first_callback_timeout_on_a_stopped_stream_aborts_at_once(monkeypatch):
    """PortAudio reporting the stream inactive is a dead stream: no reason to
    make the user talk into it for the hard limit."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller.start_recording()
    capture = FakeCapture.instances[-1]
    capture.stream_is_active = lambda: False

    controller._on_audio_callback_watchdog_timeout()

    assert capture.stopped is True
    assert controller._audio_capture is None
    assert overlay.states[-1][0] == "Error"
    controller.shutdown()
    _ = app


def test_audio_callback_watchdog_aborts_batch_without_transcribing_late_audio(
    monkeypatch,
    caplog,
):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    with caplog.at_level(logging.ERROR, logger="test.controller"):
        controller.start_recording()
        capture = FakeCapture.instances[-1]
        # Simulate the exact timeout race: bytes arrive after the watchdog's
        # callback-count check but before capture.stop() snapshots the buffer.
        capture._wav_bytes = b"late audio"

        _expire_first_callback_watchdog(controller)

    assert capture.stopped is True
    assert controller._audio_capture is None
    assert overlay.states[-1] == (
        "Error",
        "Microphone capture started but did not deliver audio. Please retry.",
    )
    assert "audio_capture_callback_timeout mode=batch" in caplog.text
    assert "audio_capture_empty mode=batch" not in caplog.text
    assert controller._jobs == {}
    assert controller._last_failed_wav_bytes == b"late audio"
    controller.shutdown()
    _ = app


def test_audio_callback_watchdog_ignores_capture_that_received_audio(monkeypatch):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller.start_recording()
    capture = FakeCapture.instances[-1]
    capture.has_received_audio = True

    controller._on_audio_callback_watchdog_timeout()

    assert capture.stopped is False
    assert controller._audio_capture is capture
    controller.shutdown()
    _ = app


def test_stop_recording_logs_pre_stop_warm_stream_context(caplog):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()

    class WarmCapture(FakeCapture):
        def __init__(self):
            super().__init__()
            self.uses_warm_stream = True
            self.callback_count = 7
            self._wav_bytes = b""

        def stop(self, *, drain=True):
            self.uses_warm_stream = False
            return super().stop(drain=drain)

    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    capture = WarmCapture()
    controller._audio_capture = capture

    with caplog.at_level(logging.ERROR, logger="test.controller"):
        controller.stop_recording()

    assert "audio_capture_empty mode=batch warm_stream=True callback_count=7" in (
        caplog.text
    )
    controller.shutdown()
    _ = app


def test_audio_callback_watchdog_aborts_streaming_capture(monkeypatch, caplog):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    with caplog.at_level(logging.ERROR, logger="test.controller"):
        controller.start_recording()
        connect_thread = controller._stream_connect_thread
        capture = FakeCapture.instances[-1]
        _expire_first_callback_watchdog(controller)

    assert capture.stopped is True
    connect_thread.join(timeout=3)
    assert not connect_thread.is_alive()
    assert transcriber.aborted is True
    assert controller._audio_capture is None
    assert overlay.states[-1][0] == "Error"
    assert (
        "Microphone capture started but did not deliver audio" in overlay.states[-1][1]
    )
    assert "audio_capture_callback_timeout mode=streaming" in caplog.text
    controller.shutdown()
    _ = app


def test_streaming_stop_keeps_a_chunk_arriving_during_capture_handoff(monkeypatch):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    transcriber = FakeStreamingTranscriber()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )
    controller, app = _make_controller(settings_store=FakeSettingsStore(settings))
    _start_connected_stream(controller)
    read_capture_context = controller._audio_capture_runtime_context
    last_chunk = b"\x00\x20" * 640

    def capture_context_with_audio(capture):
        # Deliver a callback after Stop detaches the capture from the UI,
        # while AudioCapture still accepts the block into the WAV.
        capture.chunk_callback(last_chunk)
        return read_capture_context(capture)

    monkeypatch.setattr(
        controller, "_audio_capture_runtime_context", capture_context_with_audio
    )

    controller.stop_recording()

    assert transcriber.chunks == [last_chunk]
    assert controller._stopping_capture is None
    controller.shutdown()
    _ = app


def test_stop_recording_streaming_with_abort_requested(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    capture = FakeCapture()

    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller._audio_capture = capture
    controller._streaming_recording = True
    controller._stream_abort_requested = True
    controller._active_stream_transcriber = transcriber
    controller.stop_recording()
    # abort path taken — should show Error, not finalize
    assert overlay.states[-1][0] == "Error"
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _transcribe_worker error branches
# ---------------------------------------------------------------------------


def test_transcribe_worker_emits_not_implemented_error():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._executor = ImmediateExecutor()

    class PlaceholderTranscriber:
        def transcribe_batch(self, wav):
            raise NotImplementedError("OpenAI provider not implemented yet")

    controller._get_or_create_transcriber = (  # type: ignore[method-assign]
        lambda _settings: PlaceholderTranscriber()
    )

    settings_snapshot = AppSettings(engine="openai", hotkey=FALLBACK_HOTKEY)
    controller._transcribe_worker(1, b"audio", settings_snapshot)

    assert overlay.states[-1][0] == "Error"
    assert "not implemented" in overlay.states[-1][1].lower()
    controller.shutdown()
    _ = app


def test_transcribe_worker_still_reports_when_the_lease_close_dies(monkeypatch):
    """The terminal signal sits after the `finally` that releases the lease.

    So a lease whose close raised took the whole result with it: no
    `transcription_ready`, no `transcription_failed`, and the overlay left in
    Processing with no error and no Retry for the rest of the session. The
    guard is in `release()` rather than in each of the three workers that have
    this shape, and this is the integration check that it holds.
    """
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._executor = ImmediateExecutor()
    ready: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: ready.append((token, text))
    )

    class Runtime:
        def transcribe_batch(self, wav):
            return "the dictated words"

        def close(self):
            raise BaseException("close died")

    def _lease(*_args, **_kwargs):
        controller._increment_transcriber_runtime_count()
        return controller_module._TranscriberRuntimeLease(
            controller,
            Runtime(),
            owns_shared_lock=False,
            close_on_release=True,
        )

    monkeypatch.setattr(controller, "_acquire_transcriber_runtime", _lease)

    settings_snapshot = AppSettings(engine="local", hotkey=FALLBACK_HOTKEY)
    controller._active_request_token = 1
    controller._transcribe_worker(1, b"audio", settings_snapshot)

    assert ready == [(1, "the dictated words")], (
        "the transcript was produced and then lost with the close error; the "
        f"overlay is still on {overlay.states[-1:]}"
    )
    assert controller._transcription_runtime_active() is False
    controller.shutdown()
    _ = app


def test_transcribe_worker_emits_unexpected_error():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._executor = ImmediateExecutor()

    class BrokenTranscriber:
        def transcribe_batch(self, wav):
            raise RuntimeError("something went wrong")

    controller._get_or_create_transcriber = (  # type: ignore[method-assign]
        lambda _settings: BrokenTranscriber()
    )

    settings_snapshot = AppSettings(engine="local", hotkey=FALLBACK_HOTKEY)
    controller._transcribe_worker(1, b"audio", settings_snapshot)

    assert overlay.states[-1][0] == "Error"
    assert "Unexpected" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_transcribe_worker_empty_batch_text_is_a_failure():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._executor = ImmediateExecutor()
    controller._last_transcript = "kept"

    class EmptyTranscriber:
        def transcribe_batch(self, wav):
            return "  "

    controller._get_or_create_transcriber = (  # type: ignore[method-assign]
        lambda _settings: EmptyTranscriber()
    )

    settings_snapshot = AppSettings(engine="local", hotkey=FALLBACK_HOTKEY)
    job = controller._register_transcription_job(3, settings_snapshot, "batch")
    controller._active_request_token = 3
    controller._store_request_audio(3, b"spoken-audio", settings_snapshot)
    controller._transcribe_worker(3, b"spoken-audio", settings_snapshot, job)

    assert overlay.states[-1][0] == "Error"
    assert "no text" in overlay.states[-1][1].lower()
    assert controller._last_failed_wav_bytes == b"spoken-audio"
    assert controller._last_transcript == "kept"
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _finalize_stream_worker error branches
# ---------------------------------------------------------------------------


def test_a_canceled_finalize_reports_a_cancel_even_if_the_abort_dies(monkeypatch):
    """What the abort does cannot change the fact that this was a cancel.

    `terminal_kind = "canceled"` used to be assigned *below* the abort, whose
    own `except Exception` does not cover a `BaseException` -- and
    `abort_stream()` drains a provider socket and runs its callbacks, so one
    escaping from a callback left `terminal_kind` at its `"failed"`
    initialiser. The user who had just pressed Cancel then got a tray
    notification reading "Recording ... failed: Unexpected streaming error".
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    canceled: list[int] = []
    failed: list[tuple[int, str]] = []
    controller.transcription_canceled.connect(canceled.append)
    controller.transcription_failed.connect(
        lambda token, message: failed.append((token, message))
    )

    class DyingTranscriber:
        def abort_stream(self):
            raise BaseException("the provider callback died")

    job = controller._register_transcription_job(7, settings, "streaming")
    job.aborting = True

    controller._finalize_stream_worker(7, DyingTranscriber(), job)

    assert canceled == [7], (failed, canceled)
    assert failed == [], "a cancel was reported to the user as a failure"
    controller.shutdown()
    _ = app


def test_finalize_stream_worker_no_transcriber_emits_error():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._finalize_stream_worker(1, None)
    assert overlay.states[-1][0] == "Error"
    assert "not initialized" in overlay.states[-1][1].lower()
    controller.shutdown()
    _ = app


def test_finalize_stream_worker_exception_emits_error():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    transcriber = FakeStreamingTranscriber(stop_raises=RuntimeError("boom"))
    controller._finalize_stream_worker(1, transcriber)
    assert overlay.states[-1][0] == "Error"
    assert "Unexpected" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _on_stream_audio_chunk edge cases
# ---------------------------------------------------------------------------


def test_on_stream_audio_chunk_skips_when_no_capture():
    controller, app = _make_controller()
    controller._audio_capture = None
    controller._active_stream_transcriber = FakeStreamingTranscriber()
    # Should not raise
    controller._on_stream_audio_chunk(b"data")
    controller.shutdown()
    _ = app


def test_on_stream_audio_chunk_skips_when_abort_requested():
    controller, app = _make_controller()
    controller._audio_capture = FakeCapture()
    transcriber = FakeStreamingTranscriber()
    controller._active_stream_transcriber = transcriber
    controller._stream_abort_requested = True
    controller._on_stream_audio_chunk(b"data")
    assert transcriber.chunks == []
    controller.shutdown()
    _ = app


def test_on_stream_audio_chunk_reports_push_error_once():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._audio_capture = FakeCapture()
    controller._active_stream_transcriber = FakeStreamingTranscriber(
        push_raises=RuntimeError("push failed")
    )
    controller._stream_chunk_error_reported = False

    controller._on_stream_audio_chunk(b"data")
    error_count_1 = sum(1 for s, _ in overlay.states if s == "Error")
    # Second push should NOT emit another error
    controller._on_stream_audio_chunk(b"data2")
    error_count_2 = sum(1 for s, _ in overlay.states if s == "Error")
    assert error_count_2 == error_count_1  # Only reported once

    controller.shutdown()
    _ = app


def test_on_transcription_partial_ignored_after_abort_requested():
    controller, app = _make_controller(overlay=FakeOverlay())
    controller._streaming_recording = True
    controller._audio_capture = object()
    controller._stream_abort_requested = True
    controller._stream_live_text = "hello world"

    controller._on_transcription_partial("hello world again")

    assert controller._stream_live_text == "hello world"
    controller.shutdown()
    _ = app


def _start_connected_stream(controller):
    """Exercise a failed live push after the provider handshake and flush."""
    controller.start_recording()
    thread = controller._stream_connect_thread
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_stream_runtime_failure_cleans_up_active_session(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    last_recording_store = FakeLastRecordingStore()
    transcriber = FakeStreamingTranscriber(push_raises=RuntimeError("push failed"))
    FakeCapture.instances = []

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )

    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        last_recording_store=last_recording_store,
    )
    _start_connected_stream(controller)

    capture = FakeCapture.instances[-1]
    capture.chunk_callback(b"data")

    assert capture.stopped is True
    assert controller._audio_capture is None
    assert transcriber.aborted is True
    assert controller._last_failed_wav_bytes == b"RIFF"
    assert last_recording_store.saved == [(b"RIFF", False)]
    assert last_recording_store.failed == ["Streaming chunk push failed: push failed"]
    assert overlay.states[-1][0] == "Error"
    assert "preserved in memory" in overlay.states[-1][1].lower()

    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("persisted", "archived"),
    [
        pytest.param(True, False, id="managed recording only"),
        pytest.param(True, True, id="managed and archived"),
        pytest.param(False, False, id="write refused"),
    ],
)
def test_a_push_failure_during_stop_keeps_the_collected_recording(
    monkeypatch, tmp_path, persisted, archived
):
    wav = pcm16_wav_bytes(b"\x00\x20" * 1600, 16000)
    transcriber = FakeStreamingTranscriber(push_raises=RuntimeError("queue full"))

    class DrainingCapture(FakeCapture):
        def stop(self, *, drain=True):
            assert drain

            def deliver_late_audio():
                transcriber.on_partial("words before the failure")
                self.chunk_callback(b"late audio")

            callback = threading.Thread(target=deliver_late_audio)
            callback.start()
            callback.join(timeout=2)
            assert not callback.is_alive()
            self._wav_bytes = wav
            return super().stop(drain=drain)

    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
        save_all_recordings=archived,
        recordings_dir=str(tmp_path / "recordings"),
    )
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    store._available = True
    history = TranscriptHistoryStore(tmp_path / "history.json")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", DrainingCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        history_store=history,
        overlay=overlay,
    )
    try:
        _start_connected_stream(controller)
        capture = controller._audio_capture
        controller.stop_recording()
        app.processEvents()

        errors = [detail for state, detail in overlay.states if state == "Error"]
        assert len(errors) == 1
        assert errors[0].startswith("Streaming chunk push failed: queue full")
        assert "use Retry" in errors[0]
        assert ("last recording file" in errors[0]) is persisted
        assert overlay.state_kwargs[-1].get("error_action") is None
        assert transcriber.aborted and not transcriber.stopped
        assert not controller._jobs
        assert controller._last_failed_wav_bytes == wav
        recording_id = "saved-1" if persisted else ""
        assert controller._last_failed_recording_id == recording_id
        assert store.saved == ([(wav, False)] if persisted else [])
        assert store.failed_ids == ([recording_id] if persisted else [])
        (entry,) = history.recent_entries(10)
        assert entry.text == "words before the failure"
        assert entry.source_recording_id == recording_id
        # A partial needs its own durable copy even when the archive
        # rotates or the next capture replaces the managed slot.
        kept = Path(entry.source_audio_path)
        assert kept.read_bytes() == wav
        assert kept.name.startswith(("unfinished_", "kept_"))
        if archived:
            assert kept != capture.last_saved_path
        submit = MagicMock()
        monkeypatch.setattr(controller, "_submit_batch_transcription", submit)
        assert controller.retry_last_transcription()
        submit.assert_called_once()
        assert submit.call_args.args[0] == wav
        assert submit.call_args.kwargs["source_recording_id"] == recording_id
    finally:
        controller.shutdown()


def test_a_dead_microphone_ends_a_deepgram_stream_once_and_keeps_the_recording(
    monkeypatch,
):
    """The microphone delivers one block and then nothing, behind a socket that
    stays open and silent (no close, no error: what a proxy that holds the TCP
    connection would look like). Deepgram's sender ends the stream itself at its
    cap, through the failure path of a failed send; the controller must see
    exactly one runtime failure, stop the capture, keep the recording for
    Retry, close the socket, and nothing later may report the failure again.
    Real `DeepgramTranscriber` on its fake socket, so the sender's thread, the
    provider's report latch and the controller's queued signal are all the
    real ones; the cap is shortened to 120 ms for the test."""
    from stt_app.transcriber.deepgram_provider import DeepgramTranscriber

    transcriber = DeepgramTranscriber(api_key="key")
    _FakeWebSocketApp.instances = []
    _FakeWebSocketApp.finalize_message = None
    monkeypatch.setattr(
        transcriber, "_get_websocket_module", lambda: _FakeWebSocketModule
    )
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    FakeCapture.instances = []
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", engine="deepgram")
        ),
        overlay=overlay,
        last_recording_store=recordings,
    )
    failures: list[str] = []
    controller.stream_runtime_failed.connect(lambda _token, text: failures.append(text))
    try:
        with _a_short_gap_after_the_first_block(monkeypatch) as begin_the_gap:
            controller.start_recording()
            connect_thread = controller._stream_connect_thread
            assert connect_thread is not None
            connect_thread.join(timeout=10)
            capture = FakeCapture.instances[-1]
            capture.chunk_callback(bytes(3200))
            begin_the_gap()
            assert _pump_until(app, lambda: overlay.state == "Error", timeout=10), (
                f"{overlay.state}: {overlay.detail}"
            )
        ws = _FakeWebSocketApp.instances[-1]
        ws.server_close()  # the server's own close, arriving after the teardown
        _pump_until(app, lambda: False, timeout=0.3)

        assert failures == [_SHORT_GAP_CAP_ERROR]
        assert capture.stopped is True
        assert controller._audio_capture is None
        assert ws.closed is True, "the stream's socket was left open"
        assert controller._last_failed_wav_bytes == b"RIFF"
        assert recordings.saved == [(b"RIFF", False)]
        assert len(recordings.failed) == 1
        assert _SHORT_GAP_CAP_ERROR in recordings.failed[0]
        assert [state for state, _detail in overlay.states].count("Error") == 1
        assert _SHORT_GAP_CAP_ERROR in overlay.states[-1][1]
    finally:
        controller.shutdown()
        transcriber.abort_stream()
    _ = app


# ---------------------------------------------------------------------------
# _on_transcription_ready streaming: no speech
# ---------------------------------------------------------------------------


def test_on_transcription_ready_streaming_no_speech():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._active_session_mode = "streaming"
    controller._stream_committed_text = ""
    controller._target_window_handle = 555
    controller._on_transcription_ready("   ")
    assert overlay.states[-1][0] == "Done"
    assert "No speech" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _abort_streaming_session: finalize_stream=True and no abort_stream
# ---------------------------------------------------------------------------


def test_abort_streaming_session_with_finalize(monkeypatch):
    controller, app = _make_controller()
    monkeypatch.setattr(controller, "_play_abort_beep", lambda: None)
    transcriber = FakeStreamingTranscriber()
    controller._active_stream_transcriber = transcriber
    controller._audio_capture = FakeCapture()
    controller._streaming_recording = True

    controller._abort_streaming_session("test reason", beep=False, finalize_stream=True)
    assert transcriber.stopped is True
    assert transcriber.aborted is False
    controller.shutdown()
    _ = app


def test_abort_streaming_session_without_abort_stream_method(monkeypatch):
    """If transcriber doesn't have abort_stream, falls back to stop_stream."""
    controller, app = _make_controller()
    monkeypatch.setattr(controller, "_play_abort_beep", lambda: None)

    class NoAbortTranscriber:
        def __init__(self):
            self.stopped = False

        def stop_stream(self):
            self.stopped = True
            return "final"

    transcriber = NoAbortTranscriber()
    controller._active_stream_transcriber = transcriber
    controller._audio_capture = FakeCapture()
    controller._streaming_recording = True

    controller._abort_streaming_session("test", beep=False, finalize_stream=False)
    assert transcriber.stopped is True
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _play_abort_beep (Linux fallback to Qt beep)
# ---------------------------------------------------------------------------


def test_play_abort_beep_does_not_raise_on_linux():
    """On Linux, winsound is unavailable. _play_abort_beep should not raise."""
    controller, app = _make_controller()
    # Should complete without error (falls back to Qt beep or silently passes)
    controller._play_abort_beep()
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _register_hotkey_with_fallback when preferred == fallback
# ---------------------------------------------------------------------------


def test_register_hotkey_fails_when_preferred_equals_fallback():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY)

    class AlwaysFailHotkey:
        def register(self, hotkey):
            raise ValueError("blocked")

        def unregister(self):
            pass

    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=AlwaysFailHotkey(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
    )
    result = controller._register_hotkey_with_fallback()
    assert result is False
    assert "Pick a different hotkey" in (controller._hotkey_notice or "")
    # Nothing is registered, so the reclaim timer must keep trying.
    assert controller._hotkey_reclaim_timer.isActive()
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# toggle_recording delegates correctly
# ---------------------------------------------------------------------------


def test_toggle_starts_then_stops(monkeypatch):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    controller._executor = ImmediateExecutor()

    # First toggle: should start recording
    controller.toggle_recording()
    assert controller._audio_capture is not None

    # Second toggle: should stop recording
    controller.toggle_recording()
    assert controller._audio_capture is None
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _on_transcription_failed
# ---------------------------------------------------------------------------


def test_on_transcription_failed_shows_error():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._on_transcription_failed("Something went wrong")
    assert overlay.states[-1][0] == "Error"
    assert "Something went wrong" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# Retry / cancel actions
# ---------------------------------------------------------------------------


def test_retry_last_transcription_returns_false_without_failed_audio():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)

    ok = controller.retry_last_transcription()

    assert ok is False
    assert overlay.states[-1][0] == "Error"
    assert "No failed transcription" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_retry_without_failed_audio_leaves_a_live_recording_visible(monkeypatch):
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(overlay=overlay)
    notices = []
    controller.busy_overlay_error.connect(notices.append)
    controller.start_recording()
    capture = controller._audio_capture
    listening = overlay.states[-1]
    assert listening[0] == "Listening"

    assert controller.retry_last_transcription() is False

    assert overlay.states[-1] == listening
    assert controller._audio_capture is capture
    assert notices == ["No failed transcription to retry."]
    controller.shutdown()
    _ = app


def test_retry_last_transcription_resubmits_failed_audio():
    controller, app = _make_controller()
    captured = []
    controller._last_failed_wav_bytes = b"wav-bytes"
    controller._executor = ImmediateExecutor()
    controller._settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="openai",
        openai_model="gpt-4o-transcribe",
    )

    def fake_worker(request_token, wav_bytes, snapshot, job=None):
        captured.append(
            (request_token, wav_bytes, snapshot.engine, snapshot.openai_model)
        )

    controller._transcribe_worker = fake_worker  # type: ignore[method-assign]

    ok = controller.retry_last_transcription()

    assert ok is True
    assert captured == [(1, b"wav-bytes", "openai", "gpt-4o-transcribe")]
    controller.shutdown()
    _ = app


def test_stop_recording_persists_last_recording_and_marks_transcribing(monkeypatch):
    overlay = FakeOverlay()
    last_recording_store = FakeLastRecordingStore()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        overlay=overlay,
        last_recording_store=last_recording_store,
    )
    controller._executor = ImmediateExecutor()
    submitted = []

    def fake_worker(request_token, wav_bytes, snapshot, job=None):
        submitted.append((request_token, wav_bytes, snapshot.mode, snapshot.model_size))

    controller._transcribe_worker = fake_worker  # type: ignore[method-assign]

    controller.start_recording()
    controller.stop_recording()

    assert last_recording_store.saved == [(b"RIFF", False)]
    # The default model, whatever it is -- this test is about the recording
    # being persisted and marked, not about which model transcribes it.
    assert last_recording_store.transcribing == [("local", DEFAULT_MODEL_SIZE, "batch")]
    assert submitted == [(1, b"RIFF", "batch", DEFAULT_MODEL_SIZE)]
    controller.shutdown()
    _ = app


def test_vad_auto_stop_marshals_stop_recording_to_qt_thread():
    controller, app = _make_controller()
    main_thread_id = threading.get_ident()

    class _ThreadTrackingCapture(FakeCapture):
        def __init__(self):
            super().__init__()
            self._wav_bytes = b""
            self.stop_thread_id = None

        def stop(self, *, drain=True):
            self.stop_thread_id = threading.get_ident()
            return super().stop(drain=drain)

    capture = _ThreadTrackingCapture()
    controller._audio_capture = capture
    worker = threading.Thread(
        target=controller.vad_auto_stop_requested.emit, args=(capture,)
    )

    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert capture.stop_thread_id is None

    app.processEvents()

    assert capture.stop_thread_id == main_thread_id
    assert controller._audio_capture is None
    controller.shutdown()
    _ = app


def test_a_queued_vad_stop_cannot_stop_a_newer_capture(monkeypatch):
    controller, app = _make_controller()
    stopped = []
    monkeypatch.setattr(controller, "stop_recording", lambda: stopped.append(True))
    try:
        first = controller._build_audio_capture()
        second = controller._build_audio_capture()
        controller._audio_capture = first
        worker = threading.Thread(target=first.auto_stop_callback)
        worker.start()
        worker.join(timeout=2)
        assert not worker.is_alive()
        controller._audio_capture = second
        app.processEvents()
        assert stopped == []
        assert controller._audio_capture is second
    finally:
        controller.shutdown()


def test_cancel_current_action_stops_active_batch_recording():
    overlay = FakeOverlay()
    last_recording_store = FakeLastRecordingStore()
    controller, app = _make_controller(
        overlay=overlay,
        last_recording_store=last_recording_store,
    )
    capture = FakeCapture()
    controller._audio_capture = capture
    controller._streaming_recording = False
    controller._preload_future = _RunningFuture()

    controller.cancel_current_action()

    assert capture.stopped is True
    assert controller._audio_capture is None
    assert overlay.states[-1][0] == "Done"
    assert "canceled" in overlay.states[-1][1].lower()
    assert "last recording" in overlay.states[-1][1].lower()
    assert last_recording_store.saved == [(b"RIFF", False)]
    assert last_recording_store.canceled == ["Recording canceled before transcription."]
    assert controller._preload_cancel_requested is False
    controller.shutdown()
    _ = app


def test_a_cancel_whose_capture_cannot_be_stopped_says_so(caplog):
    """A cancel must report a capture that refuses to stop, not swallow it.

    `AudioCapture.stop` concatenates every recorded chunk and encodes the WAV,
    so it raises on exactly the recording that is worth the most -- a long one
    that no longer fits in memory. The normal stop path logs that; this path
    caught it and did nothing, so the recording vanished while its own log
    line reported `audio_bytes=0`, which is what an instant cancel looks like.
    """
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)

    class _RefusingCapture(FakeCapture):
        def stop(self, *, drain=True):
            raise RuntimeError("PortAudio refused to stop the stream")

    controller._audio_capture = _RefusingCapture()
    controller._streaming_recording = False

    with caplog.at_level(logging.ERROR, logger="test.controller"):
        controller.cancel_current_action()

    assert controller._audio_capture is None
    assert "Failed to stop active audio capture" in caplog.text
    # The cancel itself still completes.
    assert overlay.states[-1][0] == "Done"
    controller.shutdown()
    _ = app


def test_cancel_current_action_marks_inflight_transcription_as_canceled():
    overlay = FakeOverlay()
    last_recording_store = FakeLastRecordingStore()
    controller, app = _make_controller(
        overlay=overlay,
        last_recording_store=last_recording_store,
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._active_request_token = 7
    last_recording_store.save_recording(b"wav", keep_after_success=False)
    controller._register_transcription_job(7, settings, "batch")
    controller._preload_future = _RunningFuture()
    last_recording_store._available = True

    controller.cancel_current_action()

    assert overlay.states[-1] == ("Done", "Transcription canceled.")
    assert controller._jobs[7].aborting is True
    assert controller._active_request_token is None
    assert last_recording_store.canceled == ["Transcription canceled by user."]
    assert last_recording_store.canceled_ids == ["rec-1"]
    assert controller._preload_cancel_requested is False
    controller.shutdown()
    _ = app


def test_cancel_current_action_marks_the_recording_canceled_with_no_job_to_stop():
    """The token without a job is the one cancel `_request_job_stop` cannot mark."""
    overlay = FakeOverlay()
    last_recording_store = FakeLastRecordingStore()
    controller, app = _make_controller(
        overlay=overlay,
        last_recording_store=last_recording_store,
    )
    controller._active_request_token = 7
    last_recording_store._available = True

    controller.cancel_current_action()

    assert controller._active_request_token is None
    assert last_recording_store.canceled == ["Transcription canceled by user."]
    controller.shutdown()
    _ = app


def test_the_queue_rows_x_marks_the_foreground_recording_canceled():
    """The X on the foreground row marks the store as the cancel hotkey does.

    It did not: the job is background from the cancel on, and a background
    failure marks nothing, so the store kept "transcribing" for a job that
    had ended while the hotkey road wrote "canceled" (the wave-13 reach
    lens).
    """
    overlay = FakeOverlay()
    last_recording_store = FakeLastRecordingStore()
    controller, app = _make_controller(
        overlay=overlay,
        last_recording_store=last_recording_store,
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._active_request_token = 7
    last_recording_store.save_recording(b"wav", keep_after_success=False)
    controller._register_transcription_job(7, settings, "batch")
    last_recording_store._available = True

    controller.cancel_queued_transcription(7)

    assert controller._jobs[7].aborting is True
    assert controller._active_request_token is None
    assert last_recording_store.canceled == ["Transcription canceled by user."]
    assert last_recording_store.canceled_ids == ["rec-1"]
    controller.shutdown()
    _ = app


class _StoreWithIds(FakeLastRecordingStore):
    """Holds the id the test set: a save keeps it, so the test moves the slot
    by assigning `recording_id` and a stop road's job carries that id."""

    def __init__(self, recording_id: str):
        super().__init__()
        self.recording_id = recording_id

    def _assign_recording_id(self) -> None:
        return


@pytest.mark.parametrize(
    ("recording_id", "expected_marks", "expected_ids"),
    [
        pytest.param(
            "rec-7", ["Transcription canceled by user."], ["rec-7"], id="known id"
        ),
        pytest.param("", [], [], id="unknown id"),
    ],
)
def test_the_queue_rows_x_on_an_older_row_is_keyed_to_that_jobs_recording(
    recording_id, expected_marks, expected_ids
):
    """An older row's X never relabels the newest recording.

    The mark carries the job's own recording id like the completion and
    failure marks do, and a job whose id is unknown is marked only while
    it is the foreground one -- here a newer token owns the session.
    """
    overlay = FakeOverlay()
    last_recording_store = _StoreWithIds(recording_id)
    controller, app = _make_controller(
        overlay=overlay,
        last_recording_store=last_recording_store,
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(7, settings, "batch")
    assert controller._jobs[7].source_recording_id == recording_id
    last_recording_store.recording_id = "rec-8"
    controller._active_request_token = 8
    controller._register_transcription_job(8, settings, "batch")
    last_recording_store._available = True

    controller.cancel_queued_transcription(7)

    assert controller._jobs[7].aborting is True
    assert controller._active_request_token == 8
    assert last_recording_store.canceled == expected_marks
    assert last_recording_store.canceled_ids == expected_ids
    controller.shutdown()
    _ = app


class _StoreThatAssignsIds(_StoreWithIds):
    """Hands back a fresh id for every recording it saves, as the real store
    does, or refuses the write."""

    def __init__(self, recording_id: str, *, save_raises: bool = False):
        super().__init__(recording_id)
        self.save_raises = save_raises
        self.saves = 0

    def save_recording(
        self, wav_bytes: bytes, *, keep_after_success: bool, language_mode: str = ""
    ):
        if self.save_raises:
            raise OSError("disk full")
        super().save_recording(
            wav_bytes,
            keep_after_success=keep_after_success,
            language_mode=language_mode,
        )
        self.saves += 1
        self.recording_id = f"saved-{self.saves}"
        return SimpleNamespace(recording_id=self.recording_id)


def test_the_retry_keys_every_mark_by_the_failed_recordings_own_id():
    """The retry transcribes W's bytes and marks W's slot, never the slot's
    current holder: the id is taken from the failed job when its audio is
    retained, handed to the retry's job, and keys the transcribing and
    completion marks."""
    store = _StoreWithIds("rec-W")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    captured = []
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda token, wav, _snapshot, job=None: captured.append((token, wav))
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(3, settings, "batch")
    controller._active_request_token = 3
    controller._store_request_audio(3, b"wav-W", settings)

    controller._on_transcription_failed("model exploded", request_token=3)

    assert store.failed_ids == ["rec-W"]
    assert controller._last_failed_wav_bytes == b"wav-W"
    assert controller._last_failed_recording_id == "rec-W"

    # A newer recording holds the store's slot when Retry is pressed.
    store.recording_id = "rec-A"

    assert controller.retry_last_transcription() is True

    retry_token = controller._active_request_token
    retry_job = controller._jobs[retry_token]
    assert captured == [(retry_token, b"wav-W")]
    assert retry_job.source_recording_id == "rec-W"
    assert retry_job.marks_last_recording is True
    assert store.transcribing_ids == ["rec-W"]

    controller._on_transcription_ready("retried", request_token=retry_token)

    assert store.completed_ids == ["rec-W"]
    assert controller._last_failed_wav_bytes == b""
    assert controller._last_failed_recording_id == ""
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("road", ["completed", "failed", "canceled"])
@pytest.mark.parametrize(
    ("retained_id", "expected_ids"),
    [
        pytest.param("rec-W", ["rec-W"], id="the failed recording's own id"),
        pytest.param("", [], id="an identity the store never received"),
    ],
)
def test_the_retry_jobs_marks_follow_the_retained_identity(
    road, retained_id, expected_ids
):
    """A retry marks the recording whose bytes it transcribes, keyed by the
    identity retained with them, and marks nothing when that identity is
    unknown: the store's slot then holds someone else's recording, which an
    unconditional write would relabel or delete."""
    store = _StoreWithIds("rec-A")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    controller._last_failed_wav_bytes = b"retained"
    controller._last_failed_recording_id = retained_id

    assert controller.retry_last_transcription() is True

    token = controller._active_request_token
    job = controller._jobs[token]
    assert job.source_recording_id == retained_id
    assert job.marks_last_recording is bool(retained_id)
    assert store.transcribing_ids == expected_ids
    if road == "completed":
        controller._on_transcription_ready("retried", request_token=token)
        assert store.completed_ids == expected_ids
    elif road == "failed":
        controller._on_transcription_failed("boom", request_token=token)
        assert store.failed_ids == expected_ids
    else:
        controller.cancel_current_action()
        assert store.canceled_ids == expected_ids
    assert store.transcribing_ids == expected_ids
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("persisted", [True, False], ids=["persisted", "write failed"])
def test_the_watchdog_abort_retains_the_stalled_recordings_own_id(
    monkeypatch, persisted
):
    """Late bytes kept by the first-callback watchdog carry the id the store
    handed back for them, and no id when that write failed: the slot then
    still holds the previous recording."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
    )
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = b"late audio"

    _expire_first_callback_watchdog(controller)

    assert controller._last_failed_wav_bytes == b"late audio"
    assert controller._last_failed_recording_id == ("saved-1" if persisted else "")
    assert store.recording_id == ("saved-1" if persisted else "rec-previous")
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("late_bytes", [b"late audio", b""], ids=["late bytes", "none"])
def test_the_watchdog_abort_keeps_an_older_failure_when_nothing_arrived_late(
    monkeypatch, late_bytes
):
    """The slot is written only for late bytes: a timeout with none emptied
    an older failure's only copy. And the Error offers Retry only when the
    slot holds this recording's bytes; otherwise the button transcribed the
    older failure under an Error about this recording. The failed mark is
    keyed by the id the persist handed back, like every other mark."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    store = _StoreThatAssignsIds("rec-previous")
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        overlay=overlay,
    )
    controller.start_recording()
    controller._last_failed_wav_bytes = b"older failure"
    controller._last_failed_recording_id = "rec-older"
    FakeCapture.instances[-1]._wav_bytes = late_bytes

    _expire_first_callback_watchdog(controller)

    assert overlay.state == "Error"
    if late_bytes:
        assert controller._last_failed_wav_bytes == b"late audio"
        assert controller._last_failed_recording_id == "saved-1"
        assert store.failed_ids == ["saved-1"]
        assert overlay.state_kwargs[-1].get("error_action") is None
    else:
        assert controller._last_failed_wav_bytes == b"older failure"
        assert controller._last_failed_recording_id == "rec-older"
        assert store.saves == 0
        assert store.failed_ids == []
        assert overlay.state_kwargs[-1].get("error_action") == (
            OVERLAY_ERROR_ACTION_NONE
        )
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("persisted", [True, False], ids=["persisted", "write failed"])
def test_a_stream_runtime_failure_retains_the_sessions_own_id(monkeypatch, persisted):
    """The audio a dying stream runtime keeps for Retry carries the id the
    teardown's persist handed back, and no id when that write failed."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    transcriber = FakeStreamingTranscriber(push_raises=RuntimeError("push failed"))
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
    )
    _start_connected_stream(controller)

    FakeCapture.instances[-1].chunk_callback(b"data")

    assert transcriber.aborted is True
    assert controller._last_failed_wav_bytes == b"RIFF"
    assert controller._last_failed_recording_id == ("saved-1" if persisted else "")
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("late_audio", [True, False], ids=["late audio", "no audio"])
def test_streaming_watchdog_only_offers_retry_for_this_capture(monkeypatch, late_audio):
    wav = pcm16_wav_bytes(b"\x00\x20" * 640, 16_000)

    class CaptureAtDeadline(FakeCapture):
        def stop(self, *, drain=True):
            # A callback can reach the WAV buffer after the watchdog last
            # checked the callback count and before it seals the capture.
            self._wav_bytes = wav if late_audio else b""
            return super().stop(drain=drain)

    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
        save_all_recordings=False,
    )
    transcriber = FakeStreamingTranscriber()
    store = _StoreThatAssignsIds("previous")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", CaptureAtDeadline)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )
    FakeCapture.instances = []
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        overlay=overlay,
    )
    controller._last_failed_wav_bytes = b"older failure"
    controller._last_failed_recording_id = "older"
    controller._executor = ImmediateExecutor()
    retried = []
    monkeypatch.setattr(
        controller,
        "_transcribe_worker",
        lambda _token, audio, _settings, job: retried.append(
            (audio, job.source_recording_id)
        ),
    )
    _start_connected_stream(controller)

    _expire_first_callback_watchdog(controller)

    assert FakeCapture.instances[-1].stop_calls == [{"drain": False}]
    assert transcriber.aborted and not transcriber.stopped
    assert controller._audio_capture is None
    assert controller._jobs == {}
    assert retried == []
    assert overlay.state == "Error"
    if late_audio:
        assert controller._last_failed_wav_bytes == wav
        assert controller._last_failed_recording_id == "saved-1"
        assert store.failed_ids == ["saved-1"]
        assert overlay.state_kwargs[-1].get("error_action") is None
        assert controller.retry_last_transcription()
        assert retried == [(wav, "saved-1")]
    else:
        assert controller._last_failed_wav_bytes == b"older failure"
        assert controller._last_failed_recording_id == "older"
        assert store.saves == 0
        assert overlay.state_kwargs[-1].get("error_action") == (
            OVERLAY_ERROR_ACTION_NONE
        )
    controller.shutdown()
    _ = app


def test_a_different_recordings_success_leaves_the_promoted_failure_retryable():
    """The retry slot is retired by the recording it holds, never by another
    recording's success. A queued dictation Q that fails while the next one,
    X, is already recorded is promoted there and reported with "The audio
    was kept -- use Retry to try again"; X's success then emptied the slot,
    and those bytes were Q's only copy, the managed file being X's by then
    (measured on the real store, the wave-15 concurrency lens)."""
    store = _StoreWithIds("rec-Q")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    captured = []
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda token, wav, _snapshot, job=None: captured.append((token, wav))
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(3, settings, "batch")
    controller._store_request_audio(3, b"wav-Q", settings)
    store.recording_id = "rec-X"
    controller._register_transcription_job(4, settings, "batch")
    controller._store_request_audio(4, b"wav-X", settings)
    controller._active_request_token = 4
    reports: list[str] = []
    controller.background_transcription_failed.connect(reports.append)

    controller._on_transcription_failed("Q failed", request_token=3)

    assert controller._last_failed_wav_bytes == b"wav-Q"
    assert controller._last_failed_recording_id == "rec-Q"
    assert len(reports) == 1 and "use Retry" in reports[0], reports

    controller._on_transcription_ready("X done", request_token=4)

    assert store.completed_ids == ["rec-X"]
    assert controller._last_failed_wav_bytes == b"wav-Q", (
        "X's success discarded Q's only copy"
    )
    assert controller._last_failed_recording_id == "rec-Q"
    assert controller.retry_last_transcription() is True
    retry_token = controller._active_request_token
    assert captured == [(retry_token, b"wav-Q")]
    assert controller._jobs[retry_token].source_recording_id == "rec-Q"

    # The retry of the slot's own bytes is what retires it.
    controller._on_transcription_ready("Q retried", request_token=retry_token)

    assert store.completed_ids == ["rec-X", "rec-Q"]
    assert controller._last_failed_wav_bytes == b""
    assert controller._last_failed_recording_id == ""
    controller.shutdown()
    _ = app


def _a_failure_then_queued_failures(extra_failures=0):
    """W fails, then `extra_failures + 1` queued dictations fail behind a
    newer foreground session. Returns the controller, app, the submissions
    the worker saw and the store."""
    store = _StoreWithIds("rec-W")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    captured = []
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda token, wav, _snapshot, job=None: captured.append((token, wav))
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(3, settings, "batch")
    controller._active_request_token = 3
    controller._store_request_audio(3, b"wav-W", settings)
    controller._on_transcription_failed("W failed", request_token=3)
    for index in range(extra_failures + 1):
        # A newer session is the foreground, so this one fails in the background.
        store.recording_id = f"rec-Q{index}"
        controller._register_transcription_job(10 + index, settings, "batch")
        controller._store_request_audio(10 + index, f"wav-Q{index}".encode(), settings)
        controller._register_transcription_job(50 + index, settings, "batch")
        controller._active_request_token = 50 + index
        controller._on_transcription_failed(
            f"Q{index} failed", request_token=10 + index
        )
    return controller, app, captured, store


def test_a_second_failure_keeps_the_first_one_retryable():
    """The slot holds the newest failure, and the one it replaces stays
    retryable behind it: a queued dictation failing while another failure
    waited for Retry used to leave that one's only in-memory copy gone."""
    controller, app, captured, _store = _a_failure_then_queued_failures()
    assert controller._last_failed_wav_bytes == b"wav-Q0"

    assert controller.retry_last_transcription() is True
    token = controller._active_request_token
    assert captured[-1] == (token, b"wav-Q0")
    controller._on_transcription_ready("Q retried", request_token=token)

    # Q's success retired it; W is the next failure to retry.
    assert controller._last_failed_wav_bytes == b"wav-W"
    assert controller._last_failed_recording_id == "rec-W"
    assert controller.retry_last_transcription() is True
    assert captured[-1][1] == b"wav-W"
    controller._on_transcription_ready("W retried", request_token=captured[-1][0])
    assert controller._last_failed_wav_bytes == b""
    controller.shutdown()
    _ = app


def test_a_retry_delivered_in_the_background_resolves_its_failure():
    """The retry's result arrives while a newer recording owns the session:
    it is delivered to history like any queued result, and the failure it
    retried must not stay retryable (a Retry would transcribe and paste it
    a second time)."""
    controller, app, _captured, _store = _a_failure_then_queued_failures()
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    assert controller.retry_last_transcription() is True
    retry_token = controller._active_request_token
    controller._register_transcription_job(70, settings, "batch")
    controller._active_request_token = 70

    controller._on_transcription_ready("Q retried", request_token=retry_token)

    assert controller._last_failed_wav_bytes == b"wav-W"
    assert controller._older_failed_audio == []
    controller.shutdown()
    _ = app


def test_a_failed_retry_is_the_slot_again_and_is_not_stacked():
    controller, app, _captured, _store = _a_failure_then_queued_failures()
    assert controller.retry_last_transcription() is True
    retry_token = controller._active_request_token

    controller._on_transcription_failed("still failing", request_token=retry_token)

    assert controller._last_failed_wav_bytes == b"wav-Q0"
    assert controller._older_failed_audio == [(b"wav-W", "rec-W")]
    controller.shutdown()
    _ = app


def test_only_the_newest_failures_stay_retryable():
    """Memory is bounded: three failures are held, the oldest goes first."""
    controller, app, _captured, _store = _a_failure_then_queued_failures(
        extra_failures=3
    )
    held = [
        controller._last_failed_wav_bytes,
        *(wav for wav, _id in reversed(controller._older_failed_audio)),
    ]

    assert held == [b"wav-Q3", b"wav-Q2", b"wav-Q1"]
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("known", [True, False], ids=["known id", "unknown id"])
def test_a_background_success_completes_its_own_recording(known):
    """A queued transcription delivered while a newer session is active marks
    its recording completed, keyed by its own id as the foreground delivery
    does, and marks nothing for bytes the store never received. It marked
    nothing at all, so the store said "transcribing" for a transcript already
    in history, and with `save_last_wav` off its audio stayed on disk (the
    wave-17 concurrency lens, on the real store)."""
    store = _StoreWithIds("rec-A")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(
        3, settings, "batch", source_recording_id=None if known else ""
    )
    store.recording_id = "rec-B"
    controller._register_transcription_job(4, settings, "batch")
    controller._active_request_token = 4

    controller._on_transcription_ready("A done", request_token=3)

    assert store.completed_ids == (["rec-A"] if known else [])
    assert store.failed_ids == []
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("known", [True, False], ids=["known id", "unknown id"])
def test_a_background_failure_marks_its_own_recording_failed(known):
    """The failure half of the same rule: keyed like the foreground's mark,
    so the recovery prompt at the next start, which reads "failed", offers
    the recording; unmarked, it stayed "transcribing" and was never
    offered."""
    store = _StoreWithIds("rec-A")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(
        3, settings, "batch", source_recording_id=None if known else ""
    )
    controller._store_request_audio(3, b"wav A", settings)
    store.recording_id = "rec-B"
    controller._register_transcription_job(4, settings, "batch")
    controller._active_request_token = 4

    controller._on_transcription_failed("A failed", request_token=3)

    assert store.failed_ids == (["rec-A"] if known else [])
    assert store.completed_ids == []
    assert controller._last_failed_wav_bytes == b"wav A"
    controller.shutdown()
    _ = app


class _HistoryStoreThatRefuses(TranscriptHistoryStore):
    """A history write that raises -- a locked file, a full disk."""

    def add_entry(self, _entry, _limit):
        raise OSError("disk full")

    def recent_entries(self, _max_items):
        return []


@pytest.mark.parametrize("road", ["success", "failure"])
def test_a_canceled_jobs_late_end_keeps_the_cancels_mark(road):
    """The queue row's X marked the job's recording canceled; the result a
    remote provider delivers anyway is kept in history, and the store keeps
    the user's mark: a completion would delete the audio that mark keeps
    reachable for Import (`save_last_wav` off), and a failure would have the
    recovery prompt offer a recording the user had ended."""
    store = _StoreWithIds("rec-A")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(3, settings, "batch")
    controller._store_request_audio(3, b"wav A", settings)
    store.recording_id = "rec-B"
    controller._register_transcription_job(4, settings, "batch")
    controller._active_request_token = 4
    controller._request_job_stop(3, delivery="history")
    assert store.canceled_ids == ["rec-A"]

    if road == "success":
        controller._on_transcription_ready("A done", request_token=3)
    else:
        controller._on_transcription_failed("A failed", request_token=3)

    assert store.completed_ids == []
    assert store.failed_ids == []
    assert store.canceled_ids == ["rec-A"]
    controller.shutdown()
    _ = app


def test_a_background_success_whose_history_write_failed_keeps_its_audio(tmp_path):
    """With `save_last_wav` off the completion mark deletes the recording, and
    after a refused history write that audio is the transcript's only copy:
    the mark is skipped, and the refusal is logged where it happened."""
    store = _StoreWithIds("rec-A")
    controller, app = _make_controller(
        last_recording_store=store,
        history_store=_HistoryStoreThatRefuses(tmp_path / "history.json"),
    )
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(3, settings, "batch")
    store.recording_id = "rec-B"
    controller._register_transcription_job(4, settings, "batch")
    controller._active_request_token = 4

    controller._on_transcription_ready("A done", request_token=3)

    assert store.completed_ids == []
    assert store.failed_ids == []
    controller.shutdown()
    _ = app


class _StoreWhoseSlotCannotBeRead(_StoreThatAssignsIds):
    """Hands back an id for the recording it saves and refuses every read of
    the slot, as a scanner holding the freshly written state file does."""

    def load(self):
        raise OSError("state file locked")


def test_a_recordings_job_is_named_by_the_id_its_persist_handed_back(monkeypatch):
    """The stop road registers its job under the id `save_recording` handed
    back, not under a second read of the slot. Registered from the slot, a
    read refused in between answered "" while the job kept marking, unkeyed,
    whatever the slot held when it ended: demoted behind a newer recording,
    its completion deleted that recording's audio and state and its failure
    relabelled it (the wave-18 reach lens, on the real store)."""
    store = _StoreWhoseSlotCannotBeRead("rec-previous")
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        last_recording_store=store,
    )
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    controller.start_recording()
    controller.stop_recording()

    job = controller._jobs[controller._active_request_token]
    assert job.source_recording_id == "saved-1"
    assert job.marks_last_recording is True
    assert store.transcribing_ids == ["saved-1"]
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("slot", ["unreadable", "empty"])
def test_a_job_registered_from_a_slot_it_cannot_name_marks_nothing(slot):
    """A job registered from the store's slot marks only a recording it can
    name. A read that raised, or a slot holding nothing, resolved to "" while
    the job kept marking, and "" keys no write: its end marked whatever the
    slot held by then, unkeyed (the wave-18 reach lens)."""
    store = (
        _StoreWhoseSlotCannotBeRead("") if slot == "unreadable" else _StoreWithIds("")
    )
    controller, app = _make_controller(last_recording_store=store)
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")

    job = controller._register_transcription_job(3, settings, "batch")

    assert job.source_recording_id == ""
    assert job.marks_last_recording is False
    controller._mark_last_recording_completed(job, "text")
    controller._mark_last_recording_failed(job, "boom")
    assert store.completed_ids == []
    assert store.failed_ids == []
    controller.shutdown()
    _ = app


def test_a_byte_identical_recordings_success_leaves_the_promoted_failure_retryable():
    """Two recordings with the same bytes are two recordings. The slot is
    retired by the recording it holds -- the retry names it by the id kept
    beside the bytes -- and content equality alone stood in for that
    identity, so byte-identical audio from a different recording retired
    it (the wave-16 reach and concurrency lenses, each with a probe on the
    real store)."""
    store = _StoreWithIds("rec-Q")
    controller, app = _make_controller(last_recording_store=store)
    controller._executor = ImmediateExecutor()
    captured = []
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda token, wav, _snapshot, job=None: captured.append((token, wav))
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(3, settings, "batch")
    controller._store_request_audio(3, b"same wav", settings)
    store.recording_id = "rec-X"
    controller._register_transcription_job(4, settings, "batch")
    controller._store_request_audio(4, b"same wav", settings)
    controller._active_request_token = 4

    controller._on_transcription_failed("Q failed", request_token=3)
    assert controller._last_failed_recording_id == "rec-Q"

    controller._on_transcription_ready("X done", request_token=4)

    assert store.completed_ids == ["rec-X"]
    assert controller._last_failed_wav_bytes == b"same wav", (
        "X's success discarded Q's only copy on content equality alone"
    )
    assert controller._last_failed_recording_id == "rec-Q"

    assert controller.retry_last_transcription() is True
    retry_token = controller._active_request_token
    assert captured == [(retry_token, b"same wav")]
    controller._on_transcription_ready("Q retried", request_token=retry_token)

    assert store.completed_ids == ["rec-X", "rec-Q"]
    assert controller._last_failed_wav_bytes == b""
    assert controller._last_failed_recording_id == ""
    controller.shutdown()
    _ = app


def test_a_retry_of_an_unknown_identity_still_retires_the_slot():
    """ "" is an identity as well: a retry of bytes the store never received
    carries it, and its success retires the slot as a known id's does."""
    controller, app = _make_controller(last_recording_store=_StoreWithIds("rec-A"))
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    controller._last_failed_wav_bytes = b"retained"
    controller._last_failed_recording_id = ""

    assert controller.retry_last_transcription() is True
    token = controller._active_request_token
    controller._on_transcription_ready("retried", request_token=token)

    assert controller._last_failed_wav_bytes == b""
    controller.shutdown()
    _ = app


def test_two_unknown_identities_are_told_apart_by_their_bytes():
    """Two recordings the store never received share the identity "": the
    bytes are what separates them, so a success under "" retires the slot
    only when it carries the slot's own bytes."""
    controller, app = _make_controller(last_recording_store=_StoreWithIds("rec-A"))
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._last_failed_wav_bytes = b"wav-Q"
    controller._last_failed_recording_id = ""
    controller._register_transcription_job(4, settings, "batch", source_recording_id="")
    controller._store_request_audio(4, b"wav-X", settings)
    controller._active_request_token = 4

    controller._on_transcription_ready("X done", request_token=4)

    assert controller._last_failed_wav_bytes == b"wav-Q"
    assert controller._last_failed_recording_id == ""
    controller.shutdown()
    _ = app


def test_a_foreground_failure_without_audio_leaves_the_promoted_failure_retryable():
    """A failure with no bytes of its own to offer has nothing to replace the
    slot with, and clearing it discarded the previous failure's only copy.
    Q's background failure marks Q by its own id since wave 17; the fake
    records both marks."""
    store = _StoreWithIds("rec-Q")
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay, last_recording_store=store)
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(3, settings, "batch")
    controller._store_request_audio(3, b"wav-Q", settings)
    store.recording_id = "rec-X"
    controller._register_transcription_job(4, settings, "batch")
    controller._active_request_token = 4

    controller._on_transcription_failed("Q failed", request_token=3)
    assert controller._last_failed_wav_bytes == b"wav-Q"

    controller._on_transcription_failed("X failed", request_token=4)

    assert store.failed_ids == ["rec-Q", "rec-X"]
    assert overlay.state == "Error"
    assert controller._last_failed_wav_bytes == b"wav-Q"
    assert controller._last_failed_recording_id == "rec-Q"
    controller.shutdown()
    _ = app


class _EmptyCapture(FakeCapture):
    """A capture whose stop hands back no audio: a stream that died
    before it produced any."""

    def stop(self, *, drain=True):
        self.stopped = True
        return b""


def _stop_a_streaming_session(
    monkeypatch,
    store,
    transcriber,
    overlay,
    *,
    capture_cls=FakeCapture,
    before_stop=None,
):
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", capture_cls)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        overlay=overlay,
    )
    controller.start_recording()
    FakeCapture.instances[-1].chunk_callback(b"data")
    if before_stop is not None:
        before_stop(controller)
    controller.toggle_recording()
    return controller, app


def test_the_streaming_finalize_keeps_its_sessions_audio_for_retry(monkeypatch):
    """A finalize that fails keeps the session's audio for Retry like a batch
    failure does, keyed by the id its stop's persist handed back. It used to
    register no audio, so the Error offered a Retry that answered "No failed
    transcription to retry" while the slot was emptied underneath."""
    store = _StoreThatAssignsIds("rec-previous")
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber(stop_raises=RuntimeError("boom"))
    controller, app = _stop_a_streaming_session(
        monkeypatch, store, transcriber, overlay
    )
    assert _pump_until(app, lambda: overlay.state == "Error"), overlay.states

    assert transcriber.stopped is True
    assert store.failed_ids == ["saved-1"]
    assert controller._last_failed_wav_bytes == b"RIFF"
    assert controller._last_failed_recording_id == "saved-1"
    assert "use Retry" in overlay.detail, overlay.detail
    controller.shutdown()
    _ = app


def test_the_streaming_finalize_marks_transcribing_keyed_by_its_jobs_recording(
    monkeypatch,
):
    """The finalize's transcribing mark carries the job's own recording id
    like every other mark; it was the one mark still written unkeyed."""
    store = _StoreThatAssignsIds("rec-previous")
    overlay = FakeOverlay()
    controller, app = _stop_a_streaming_session(
        monkeypatch, store, FakeStreamingTranscriber(), overlay
    )

    assert store.transcribing_ids == ["saved-1"]

    assert _pump_until(app, lambda: overlay.state == "Done"), overlay.states
    assert store.completed_ids == ["saved-1"]
    controller.shutdown()
    _ = app


def test_a_finalize_whose_persist_failed_marks_nothing_and_its_retry_spares_the_slot(
    monkeypatch,
):
    """A recording road whose `save_recording` raised hands its job no
    identity rather than the store's slot, which still holds the previous
    recording: the job marks nothing, its failure is kept for Retry under
    "", and the retry's success completes -- with `save_last_wav` off,
    deletes -- nothing. Registered from the slot, the finalize marked the
    previous recording transcribing and its Retry deleted it (the wave-16
    concurrency lens, on the real store)."""
    store = _StoreThatAssignsIds("rec-previous", save_raises=True)
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber(stop_raises=RuntimeError("boom"))
    controller, app = _stop_a_streaming_session(
        monkeypatch, store, transcriber, overlay
    )
    finalize = controller._jobs[controller._active_request_token]
    assert finalize.source_recording_id == ""
    assert finalize.marks_last_recording is False
    assert store.transcribing_ids == []
    assert _pump_until(app, lambda: overlay.state == "Error"), overlay.states

    assert store.failed_ids == []
    assert controller._last_failed_wav_bytes == b"RIFF"
    assert controller._last_failed_recording_id == ""

    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    assert controller.retry_last_transcription() is True
    retry_token = controller._active_request_token
    assert controller._jobs[retry_token].marks_last_recording is False
    controller._on_transcription_ready("retried", request_token=retry_token)

    assert store.completed_ids == []
    assert store.recording_id == "rec-previous"
    assert controller._last_failed_wav_bytes == b""
    controller.shutdown()
    _ = app


def test_a_batch_stop_whose_persist_failed_hands_its_job_no_identity(
    monkeypatch, tmp_path
):
    """The batch road, same rule: the job marks nothing, its history entry
    names no recording, and the previous recording survives its success."""
    store = _StoreThatAssignsIds("rec-previous", save_raises=True)
    history = TranscriptHistoryStore(tmp_path / "history.json")
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        last_recording_store=store,
        history_store=history,
    )
    controller._executor = ImmediateExecutor()
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: None
    )
    controller.start_recording()
    controller.stop_recording()

    token = controller._active_request_token
    job = controller._jobs[token]
    assert job.source_recording_id == ""
    assert job.marks_last_recording is False
    assert store.transcribing_ids == []

    controller._on_transcription_ready("done", request_token=token)

    assert store.completed_ids == []
    assert store.recording_id == "rec-previous"
    assert [entry.source_recording_id for entry in history.load()] == [""]
    controller.shutdown()
    _ = app


def test_a_finalize_with_no_audio_of_its_own_marks_nothing(monkeypatch):
    """A streaming capture that produced no bytes persisted nothing, so the
    store's slot is the previous recording's: registered from it, the
    finalize marked that recording transcribing and then failed."""
    store = _StoreThatAssignsIds("rec-previous")
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber(stop_raises=RuntimeError("stream died"))
    controller, app = _stop_a_streaming_session(
        monkeypatch, store, transcriber, overlay, capture_cls=_EmptyCapture
    )
    finalize = controller._jobs[controller._active_request_token]
    assert store.saves == 0
    assert finalize.source_recording_id == ""
    assert finalize.marks_last_recording is False
    assert store.transcribing_ids == []
    assert _pump_until(app, lambda: overlay.state == "Error"), overlay.states

    assert store.failed_ids == []
    assert store.recording_id == "rec-previous"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("persisted", [True, False], ids=["persisted", "write failed"])
def test_an_aborted_streams_partial_names_the_recording_its_persist_wrote(
    monkeypatch, persisted, tmp_path
):
    """The abort's history entry and its canceled mark name the recording the
    abort's own persist wrote, and none when that write failed. Read from
    the store's slot, both named the previous recording -- whose audio the
    entry's Retranscribe would then have transcribed."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    history = TranscriptHistoryStore(tmp_path / "history.json")
    transcriber = FakeStreamingTranscriber()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        history_store=history,
    )
    controller.start_recording()
    FakeCapture.instances[-1].chunk_callback(b"data")

    controller.cancel_current_action()

    expected_id = "saved-1" if persisted else ""
    assert [entry.source_recording_id for entry in history.load()] == [expected_id]
    assert store.canceled_ids == ([expected_id] if persisted else [])
    controller.shutdown()
    _ = app


class _DiesAfterAPartial(FakeStreamingTranscriber):
    """Delivers one partial, then dies on the next chunk."""

    def push_audio_chunk(self, chunk: bytes, *, block_timeout_s: float | None = None):
        if self.chunks:
            raise RuntimeError("socket died")
        super().push_audio_chunk(chunk, block_timeout_s=block_timeout_s)


@pytest.mark.parametrize("persisted", [True, False], ids=["persisted", "write failed"])
def test_a_dying_streams_partial_names_the_recording_its_persist_wrote(
    monkeypatch, persisted, tmp_path
):
    """The same for the partial a dying stream runtime rescues."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    history = TranscriptHistoryStore(tmp_path / "history.json")
    transcriber = _DiesAfterAPartial()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        history_store=history,
        overlay=overlay,
    )
    controller.start_recording()
    FakeCapture.instances[-1].chunk_callback(b"first")
    FakeCapture.instances[-1].chunk_callback(b"second")

    assert overlay.state == "Error"
    assert [entry.source_recording_id for entry in history.load()] == [
        "saved-1" if persisted else ""
    ]
    controller.shutdown()
    _ = app


def test_a_finalize_failure_without_audio_of_its_own_offers_no_retry(monkeypatch):
    """`error_action=None` is the Retry button, and Retry transcribes the
    slot. A failure with no audio of its own leaves the slot to the older
    failure it holds, so the button transcribed that recording under an
    Error about this one, while the text beside it described this one
    (the wave-16 reach lens). The guidance names no last recording file
    either: this session persisted none, and the file is the older
    recording's."""
    store = _StoreThatAssignsIds("rec-previous")
    store._available = True
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber(stop_raises=RuntimeError("stream died"))

    def _hold_an_older_failure(controller):
        controller._last_failed_wav_bytes = b"older failure"
        controller._last_failed_recording_id = "rec-older"

    controller, app = _stop_a_streaming_session(
        monkeypatch,
        store,
        transcriber,
        overlay,
        capture_cls=_EmptyCapture,
        before_stop=_hold_an_older_failure,
    )
    assert _pump_until(app, lambda: overlay.state == "Error"), overlay.states

    assert overlay.state_kwargs[-1].get("error_action") == OVERLAY_ERROR_ACTION_NONE
    assert "You can start a new recording and try again." in overlay.detail
    assert "last recording file" not in overlay.detail
    assert "use Retry" not in overlay.detail
    assert controller._last_failed_wav_bytes == b"older failure"
    assert controller._last_failed_recording_id == "rec-older"
    controller.shutdown()
    _ = app


def test_a_stream_that_died_before_its_capture_produced_audio_offers_no_retry(
    monkeypatch,
):
    """The road with no job at all: the runtime dies during the recording
    and the teardown finds no bytes. The Error read "Captured audio is
    preserved in memory ... use Retry" for the older failure in the slot,
    offered its button, and marked the previous recording failed."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    store = _StoreThatAssignsIds("rec-previous")
    store._available = True
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber(push_raises=RuntimeError("push failed"))
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", _EmptyCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        overlay=overlay,
    )
    _start_connected_stream(controller)
    controller._last_failed_wav_bytes = b"older failure"
    controller._last_failed_recording_id = "rec-older"

    FakeCapture.instances[-1].chunk_callback(b"data")

    assert transcriber.aborted is True
    assert overlay.state == "Error"
    assert overlay.state_kwargs[-1].get("error_action") == OVERLAY_ERROR_ACTION_NONE
    assert "You can start a new recording and try again." in overlay.detail
    assert "use Retry" not in overlay.detail
    assert store.failed_ids == []
    assert controller._last_failed_wav_bytes == b"older failure"
    assert controller._last_failed_recording_id == "rec-older"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("persisted", [True, False], ids=["persisted", "write failed"])
def test_a_stream_runtime_failure_marks_the_recording_its_persist_wrote(
    monkeypatch, persisted
):
    """With bytes, the road keeps offering Retry for them, keys the failed
    mark by the id its persist handed back, and marks nothing when that
    write failed -- the unconditional mark relabelled the previous
    recording."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    store._available = True
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber(push_raises=RuntimeError("push failed"))
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        overlay=overlay,
    )
    _start_connected_stream(controller)

    FakeCapture.instances[-1].chunk_callback(b"data")

    assert overlay.state == "Error"
    assert overlay.state_kwargs[-1].get("error_action") is None
    assert "use Retry" in overlay.detail
    assert controller._last_failed_wav_bytes == b"RIFF"
    if persisted:
        assert store.failed_ids == ["saved-1"]
        assert "last recording file" in overlay.detail
        assert "Settings -> Import Audio -> Use last recording" in overlay.detail
    else:
        assert store.failed_ids == []
        assert "last recording file" not in overlay.detail
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("with_partial", [True, False], ids=["partial", "no partial"])
def test_an_aborted_stream_offers_no_retry(monkeypatch, with_partial):
    """The abort road never writes the slot, so its Retry button transcribed
    whatever older failure the slot held, or answered "No failed
    transcription to retry"; the aborted session's own audio is reached
    through Settings -> Import Audio -> Use last recording."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **_kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings), overlay=overlay
    )
    controller.start_recording()
    if with_partial:
        FakeCapture.instances[-1].chunk_callback(b"data")
    controller._last_failed_wav_bytes = b"older failure"
    controller._last_failed_recording_id = "rec-older"

    controller.cancel_current_action()

    assert overlay.state == "Error"
    assert overlay.detail.startswith("Streaming canceled.")
    assert ("Partial transcript" in overlay.detail) is with_partial
    assert overlay.state_kwargs[-1].get("error_action") == OVERLAY_ERROR_ACTION_NONE
    assert controller._last_failed_wav_bytes == b"older failure"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("retry_available", [True, False], ids=["kept", "not kept"])
def test_a_background_failure_shown_on_an_idle_overlay_offers_retry_only_for_its_audio(
    retry_available,
):
    """The report paints the overlay when no session owns it; its Retry is
    right only when the failure's own audio was promoted."""
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    job = controller._register_transcription_job(
        3, AppSettings(hotkey=FALLBACK_HOTKEY), "batch"
    )

    controller._report_background_failure(job, "boom", retry_available)

    assert overlay.state == "Error"
    assert ("use Retry" in overlay.detail) is retry_available
    assert overlay.state_kwargs[-1].get("error_action") == (
        None if retry_available else OVERLAY_ERROR_ACTION_NONE
    )
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("persisted", [True, False], ids=["persisted", "write failed"])
def test_a_silence_gated_recording_names_the_recording_its_persist_wrote(
    monkeypatch, tmp_path, persisted
):
    """Key the skip to the ID returned by the slot write. If the slot write
    fails, keep a separate file without relabeling the previous recording."""
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="batch",
        silence_gate_enabled=True,
        recordings_dir=str(tmp_path / "disabled_archive"),
    )
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    store.state_path = tmp_path / "last_recording.json"
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.measure_peak_windowed_rms", lambda _wav: 0.0001
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        overlay=overlay,
    )
    controller.start_recording()

    controller.stop_recording()

    assert overlay.state == "Done"
    assert overlay.detail.startswith("No speech detected")
    assert store.transcribing_ids == []
    assert store.canceled_ids == []
    assert controller._unfinished_recording_store.list_recordings() == []
    assert not (tmp_path / "disabled_archive").exists()
    if persisted:
        assert store.skipped_ids == ["saved-1"]
        assert "Settings -> Import Audio -> Use last recording" in overlay.detail
        assert not (tmp_path / "recordings").exists()
    else:
        assert store.skipped_ids == []
        [kept] = (tmp_path / "recordings").glob("kept_*.wav")
        assert str(kept) in overlay.detail
    controller.shutdown()
    _ = app


def test_retry_guidance_for_a_recording_available_only_on_disk():
    store = FakeLastRecordingStore()
    store.save_recording(b"RIFF", keep_after_success=False)
    controller, app = _make_controller(last_recording_store=store)
    try:
        detail = controller._retry_guidance()
        assert "Settings -> Import Audio -> Use last recording" in detail
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("persisted", [True, False], ids=["persisted", "write failed"])
def test_a_canceled_batch_recording_names_the_recording_its_persist_wrote(
    monkeypatch, persisted
):
    """The cancel's canceled mark is keyed by the id its persist handed back
    and skipped when that write failed, and its text calls the last
    recording file "this recording" only then. Unkeyed, the mark relabelled
    the previous recording canceled, and the text named it as this one."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="batch")
    store = _StoreThatAssignsIds("rec-previous", save_raises=not persisted)
    store._available = True
    overlay = FakeOverlay()
    FakeCapture.instances = []
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        last_recording_store=store,
        overlay=overlay,
    )
    controller.start_recording()

    controller.cancel_current_action()

    assert overlay.state == "Done"
    assert overlay.detail.startswith("Recording canceled.")
    if persisted:
        assert store.canceled_ids == ["saved-1"]
        assert "This recording is still available as the last recording file" in (
            overlay.detail
        )
    else:
        assert store.canceled_ids == []
        assert "You can start a new recording and try again." in overlay.detail
    controller.shutdown()
    _ = app


def test_cancel_current_action_keeps_completed_transcript_in_history(tmp_path):
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    history = TranscriptHistoryStore(tmp_path / "history.json")
    controller, app = _make_controller(
        overlay=overlay,
        text_inserter=inserter,
        history_store=history,
        last_recording_store=FakeLastRecordingStore(),
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._active_request_token = 9
    controller._register_transcription_job(9, settings, "batch")

    controller.cancel_current_action()
    assert overlay.states[-1] == ("Done", "Transcription canceled.")

    # A transcript that still finishes after cancel is kept in history, not
    # inserted into whatever window is focused now.
    controller._on_transcription_ready("finished anyway", request_token=9)
    assert [e.text for e in history.load()] == ["finished anyway"]
    assert inserter.calls == []
    controller.shutdown()
    _ = app


def test_transcribe_audio_file_marks_managed_last_recording_completed(
    monkeypatch,
    tmp_path,
):
    last_path = tmp_path / "last_recording.wav"
    last_path.write_bytes(b"RIFF")
    last_recording_store = FakeLastRecordingStore(str(last_path))
    last_recording_store._available = True
    controller, app = _make_controller(last_recording_store=last_recording_store)

    class _FakeTranscriber:
        def transcribe_batch(self, _path):
            return "import text"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )

    ok, text = controller.transcribe_audio_file(
        str(last_path),
        settings_override=AppSettings(
            hotkey=FALLBACK_HOTKEY,
            engine="deepgram",
            deepgram_model="nova-3",
        ),
    )

    assert ok is True
    assert text == "import text"
    assert last_recording_store.transcribing == [("deepgram", "nova-3", "import")]
    assert last_recording_store.completed == 1
    controller.shutdown()
    _ = app


def test_transcribe_audio_file_empty_model_text_is_a_failure(
    monkeypatch,
    tmp_path,
):
    last_path = tmp_path / "last_recording.wav"
    last_path.write_bytes(b"RIFF")
    last_recording_store = FakeLastRecordingStore(str(last_path))
    last_recording_store._available = True
    controller, app = _make_controller(last_recording_store=last_recording_store)

    class _FakeTranscriber:
        def transcribe_batch(self, _path):
            return "  "

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )

    ok, text = controller.transcribe_audio_file(str(last_path))

    assert ok is False
    assert "no text" in text.lower()
    assert last_recording_store.failed == [text]
    assert last_recording_store.completed == 0
    controller.shutdown()
    _ = app


def test_transcribe_audio_file_marks_managed_last_recording_failed(
    monkeypatch,
    tmp_path,
):
    last_path = tmp_path / "last_recording.wav"
    last_path.write_bytes(b"RIFF")
    last_recording_store = FakeLastRecordingStore(str(last_path))
    last_recording_store._available = True
    controller, app = _make_controller(last_recording_store=last_recording_store)

    class _FakeTranscriber:
        def transcribe_batch(self, _path):
            raise RuntimeError("provider failed")

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )

    ok, text = controller.transcribe_audio_file(str(last_path))

    assert ok is False
    assert "provider failed" in text
    assert last_recording_store.failed == ["provider failed"]
    controller.shutdown()
    _ = app


def test_import_audio_cannot_apply_an_unsaved_history_limit(monkeypatch, tmp_path):
    path = tmp_path / "recording.wav"
    path.write_bytes(b"RIFF")
    history = TranscriptHistoryStore(tmp_path / "history.json")
    controller, _app = _make_controller(history_store=history)

    class Transcriber:
        def transcribe_batch(self, _path):
            return "import result"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_args, **_kwargs: Transcriber()
    )
    try:
        for text in ("First dictation", "Second dictation"):
            controller._on_transcription_ready(text)
        override = replace(controller._settings, history_max_items=1)
        assert controller.transcribe_audio_file(
            str(path), settings_override=override
        ) == (
            True,
            "import result",
        )
        assert [entry.text for entry in history.load()] == [
            "First dictation",
            "Second dictation",
            "import result",
        ]
    finally:
        controller.shutdown()


def test_a_background_history_write_reads_retention_after_waiting_for_the_lock(
    monkeypatch, tmp_path
):
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=2))
    history = TranscriptHistoryStore(tmp_path / "history.json")
    controller, _app = _make_controller(
        settings_store=settings_store, history_store=history
    )
    started = threading.Event()
    add_entry = history.add_entry

    def signal_entry(*args, **kwargs):
        started.set()
        return add_entry(*args, **kwargs)

    try:
        controller._on_transcription_ready("First")
        controller._on_transcription_ready("Second")
        monkeypatch.setattr(history, "add_entry", signal_entry)
        worker = threading.Thread(
            target=controller._append_transcript_history,
            args=("Audio import", controller._settings, "import"),
        )
        with history._lock:
            worker.start()
            assert started.wait(timeout=2)
            settings_store.update_fields(history_max_items=0)
            imported = TranscriptHistoryEntry.new(
                text="JSON import", engine="local", model="small", mode="import"
            )
            history.append_import_entries([imported], max_items=0, confirmed_count=1)
        worker.join(timeout=3)
        assert not worker.is_alive()
        assert {entry.text for entry in history.load()} == {
            "First",
            "Second",
            "Audio import",
            "JSON import",
        }
    finally:
        controller.shutdown()


@pytest.mark.parametrize("blocked", [None, "remove backup", "refresh backup"])
def test_an_audio_import_winning_the_history_lock_applies_a_reduction_safely(
    monkeypatch, tmp_path, blocked
):
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=0))
    history_path = tmp_path / "history.json"
    history_backup = backup_path(history_path)
    history = TranscriptHistoryStore(history_path)
    path = tmp_path / "import.wav"
    path.write_bytes(b"RIFF")
    controller, _app = _make_controller(
        settings_store=settings_store, history_store=history
    )
    started = threading.Event()
    finish = threading.Event()

    class Transcriber:
        def transcribe_batch(self, _path):
            started.set()
            assert finish.wait(timeout=3)
            return "New audio import"

    write = persistence.atomic_write_text
    unlink = Path.unlink

    def refuse_refresh(file, *args, **kwargs):
        if file == history_backup and blocked in {"refresh backup", "remove backup"}:
            raise PermissionError("backup cannot be refreshed")
        return write(file, *args, **kwargs)

    def refuse_removal(file, *args, **kwargs):
        if file == history_backup and blocked == "remove backup":
            raise PermissionError("backup cannot be removed")
        return unlink(file, *args, **kwargs)

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_args, **_kwargs: Transcriber()
    )
    try:
        controller._on_transcription_ready("First dictation")
        controller._on_transcription_ready("Second dictation")
        resident = history.load()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(controller.transcribe_audio_file, str(path))
            assert started.wait(timeout=2)
            settings_store.update_fields(history_max_items=1)
            with monkeypatch.context() as fault:
                fault.setattr(persistence, "atomic_write_text", refuse_refresh)
                fault.setattr(Path, "unlink", refuse_removal)
                finish.set()
                ok, result = pending.result(timeout=3)
                if blocked == "remove backup":
                    assert not ok
                    assert "New audio import" in result
                    with pytest.raises(
                        PermissionError, match="backup cannot be removed"
                    ):
                        history.apply_max_items(1)
                else:
                    assert (ok, result) == (True, "New audio import")
                    assert history.apply_max_items(1) == 0

        if blocked == "remove backup":
            assert history.load() == resident
            history_path.unlink()
            assert TranscriptHistoryStore(history_path).load() == resident
        else:
            assert [entry.text for entry in history.load()] == ["New audio import"]
            history_path.unlink()
            expected = [] if blocked == "refresh backup" else ["New audio import"]
            assert [
                entry.text for entry in TranscriptHistoryStore(history_path).load()
            ] == expected
    finally:
        controller.shutdown()


@pytest.mark.parametrize("unreadable_backup", [False, True])
def test_a_dictation_keeps_history_when_a_malformed_limit_has_a_backup(
    tmp_path, files_no_read_gets_past, unreadable_backup
):
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings = AppSettings(history_max_items=0)
    settings_store.save(settings)
    history = TranscriptHistoryStore(tmp_path / "history.json")
    entries = [
        TranscriptHistoryEntry.new(
            text=f"Dictation {index}", engine="local", model="small", mode="batch"
        )
        for index in range(DEFAULT_HISTORY_MAX_ITEMS + 1)
    ]
    history.save(entries)
    controller, _app = _make_controller(
        settings_store=settings_store, history_store=history
    )
    primary = settings.to_dict()
    primary["history_max_items"] = None
    settings_store.path.write_text(json.dumps(primary), encoding="utf-8")
    backup = backup_path(settings_store.path)
    read_fault = files_no_read_gets_past(backup) if unreadable_backup else nullcontext()

    try:
        with read_fault:
            controller._on_transcription_ready("New dictation")

        assert [entry.text for entry in history.load()] == [
            *(entry.text for entry in entries),
            "New dictation",
        ]
        assert settings_store.load_for_edit().history_max_items == 0
    finally:
        controller.shutdown()


@pytest.mark.parametrize(
    ("settings_state", "existing_count", "backup_only"),
    [
        ("missing", DEFAULT_HISTORY_MAX_ITEMS, False),
        ("removed after startup", DEFAULT_HISTORY_MAX_ITEMS + 1, False),
        ("corrupt", DEFAULT_HISTORY_MAX_ITEMS + 1, True),
        ("malformed primary limit", DEFAULT_HISTORY_MAX_ITEMS + 1, False),
        ("malformed backup limit", DEFAULT_HISTORY_MAX_ITEMS + 1, False),
    ],
)
def test_dictation_preserves_history_at_the_limit_after_settings_loss(
    monkeypatch, tmp_path, settings_state, existing_count, backup_only
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    settings_store = SettingsStore()
    history = TranscriptHistoryStore()
    settings = AppSettings(history_max_items=0)
    settings_store.save(settings)
    entries = [
        TranscriptHistoryEntry.new(
            text=f"Dictation {index}", engine="local", model="small", mode="batch"
        )
        for index in range(existing_count)
    ]
    history.save(entries)
    if backup_only:
        history.path.unlink()

    # Main loads settings before constructing the controller.
    still_running = settings_state == "removed after startup"
    if still_running:
        settings_store.load()
        controller, _app = _make_controller(
            settings_store=settings_store, history_store=history
        )

    settings_backup = backup_path(settings_store.path)
    if settings_state in {"missing", "removed after startup"}:
        settings_store.path.unlink()
        settings_backup.unlink()
    elif settings_state == "corrupt":
        settings_store.path.write_text("{broken", encoding="utf-8")
        settings_backup.write_text("{broken", encoding="utf-8")
    else:
        primary = settings.to_dict()
        primary["history_max_items"] = None
        if settings_state == "malformed primary limit":
            settings_store.path.write_text(json.dumps(primary), encoding="utf-8")
            settings_backup.unlink()
        else:
            settings_store.path.unlink()
            settings_backup.write_text(json.dumps(primary), encoding="utf-8")

    if not still_running:
        settings_store.load()
        if backup_only:
            assert not history.path.exists()
        controller, _app = _make_controller(
            settings_store=settings_store, history_store=history
        )
    try:
        controller._on_transcription_ready("New dictation")
        assert [entry.text for entry in history.load()] == [
            *(entry.text for entry in entries),
            "New dictation",
        ]
        assert SettingsStore().load().history_max_items == 0
    finally:
        controller.shutdown()


@pytest.mark.parametrize("managed", [False, True])
def test_a_transcribed_file_history_refused_is_a_failure_that_keeps_the_text(
    monkeypatch, tmp_path, managed
):
    """History's Retranscribe said "Saved to history" for a transcript that
    was in no entry: the refused write was ignored. The failure now names the
    refusal and carries the text, and the managed last recording -- the only
    other source of that text -- is marked failed, not completed (which can
    delete its audio)."""
    last_path = tmp_path / "last_recording.wav"
    last_path.write_bytes(b"RIFF")
    other_path = tmp_path / "recording_20261023_100000_000000.wav"
    other_path.write_bytes(b"RIFF")
    last_recording_store = FakeLastRecordingStore(str(last_path))
    last_recording_store._available = True
    controller, app = _make_controller(
        last_recording_store=last_recording_store,
        history_store=_HistoryStoreThatRefuses(tmp_path / "history.json"),
    )

    class _FakeTranscriber:
        def transcribe_batch(self, _path):
            return "the retranscribed words"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )

    ok, message = controller.transcribe_audio_file(
        str(last_path if managed else other_path)
    )

    assert ok is False
    assert message.startswith("The transcript could not be saved to history")
    assert message.endswith("the retranscribed words")
    assert failure_reason(message) == (
        "The transcript could not be saved to history (see the log)."
    )
    if managed:
        assert last_recording_store.completed == 0
        assert last_recording_store.failed == [failure_reason(message)]
    controller.shutdown()
    _ = app


def test_a_refused_history_write_keeps_the_text_when_the_failure_mark_fails(
    monkeypatch, tmp_path
):
    """The managed recording's failure mark lives on the same volume as
    history.json; when it raised as well, the message lost its transcript."""
    last_path = tmp_path / "last_recording.wav"
    last_path.write_bytes(b"RIFF")

    class _StoreThatCannotMark(FakeLastRecordingStore):
        def mark_failed(self, error, *, expected_recording_id=None):
            raise OSError("disk full")

    last_recording_store = _StoreThatCannotMark(str(last_path))
    last_recording_store._available = True
    controller, app = _make_controller(
        last_recording_store=last_recording_store,
        history_store=_HistoryStoreThatRefuses(tmp_path / "history.json"),
    )

    class _FakeTranscriber:
        def transcribe_batch(self, _path):
            return "the retranscribed words"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )

    ok, message = controller.transcribe_audio_file(str(last_path))

    assert ok is False
    assert message.endswith("the retranscribed words")
    assert last_recording_store.completed == 0
    controller.shutdown()
    _ = app


def test_transcribe_audio_file_waits_for_controller_transcription_lane(
    monkeypatch,
    tmp_path,
):
    controller, app = _make_controller()
    release_lane = threading.Event()
    lane_started = threading.Event()
    import_started = threading.Event()
    result: list[tuple[bool, str]] = []

    def _occupy_lane():
        lane_started.set()
        assert release_lane.wait(timeout=2)

    class _FakeTranscriber:
        def transcribe_batch(self, _source):
            import_started.set()
            return "serialized import"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )
    controller._executor.submit(_occupy_lane)
    assert lane_started.wait(timeout=2)
    audio_path = tmp_path / "external.wav"
    audio_path.write_bytes(b"RIFF")
    import_thread = threading.Thread(
        target=lambda: result.append(controller.transcribe_audio_file(str(audio_path)))
    )

    import_thread.start()
    assert not import_started.wait(timeout=0.1)
    release_lane.set()
    import_thread.join(timeout=2)

    assert not import_thread.is_alive()
    assert import_started.is_set()
    assert result == [(True, "serialized import")]
    controller.shutdown()
    _ = app


def test_an_unreadable_unfinished_wav_cannot_be_replaced(monkeypatch, tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    saved = store.save_recording(b"previous", keep_after_success=False)
    controller, _app = _make_controller(last_recording_store=store)
    read_bytes = Path.read_bytes

    def refuse_read(path):
        if path == store.audio_path:
            raise PermissionError("locked audio file")
        return read_bytes(path)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", refuse_read)
            assert not controller._persist_last_recording_audio(b"new", "de")
            ok, reason = controller.transcribe_audio_file(str(store.audio_path))
            assert not ok
            assert "locked audio file" in reason
        assert store.load().recording_id == saved.recording_id
        assert store.audio_path.read_bytes() == b"previous"
    finally:
        controller.shutdown()


def test_managed_import_snapshot_cannot_complete_a_newer_recording(
    monkeypatch,
    tmp_path,
):
    history = TranscriptHistoryStore(tmp_path / "history.json")
    last_store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    first = last_store.save_recording(b"RIFF-first", keep_after_success=False)
    controller, app = _make_controller(
        history_store=history,
        last_recording_store=last_store,
    )
    inference_started = threading.Event()
    release_inference = threading.Event()
    received_sources: list[bytes] = []
    result: list[tuple[bool, str]] = []

    class _FakeTranscriber:
        def transcribe_batch(self, source):
            received_sources.append(bytes(source))
            inference_started.set()
            assert release_inference.wait(timeout=2)
            return "first recording transcript"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )
    import_thread = threading.Thread(
        target=lambda: result.append(
            controller.transcribe_audio_file(str(last_store.audio_path))
        )
    )

    import_thread.start()
    assert inference_started.wait(timeout=2)
    second = last_store.save_recording(b"RIFF-second", keep_after_success=False)
    release_inference.set()
    import_thread.join(timeout=2)

    assert result == [(True, "first recording transcript")]
    assert received_sources == [b"RIFF-first"]
    current = last_store.load()
    assert current is not None
    assert current.recording_id == second.recording_id
    assert current.status == "captured"
    assert last_store.audio_path.read_bytes() == b"RIFF-second"
    entries = history.load()
    assert [entry.source_recording_id for entry in entries] == [first.recording_id]
    assert [entry.source_audio_path for entry in entries] == [""]
    controller.shutdown()
    _ = app


def test_a_failed_managed_import_keeps_audio_after_the_slot_is_replaced(
    monkeypatch, tmp_path
):
    last_store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    first = last_store.save_recording(b"RIFF-first", keep_after_success=False)
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    controller, app = _make_controller(
        last_recording_store=last_store,
        unfinished_recording_store=unfinished,
    )

    def _failed_worker(*_args):
        last_store.save_recording(b"RIFF-second", keep_after_success=False)
        raise OSError("provider offline")

    monkeypatch.setattr(controller, "_transcribe_import_worker", _failed_worker)

    assert controller.transcribe_audio_file(str(last_store.audio_path)) == (
        False,
        "provider offline",
    )
    assert last_store.audio_path.read_bytes() == b"RIFF-second"
    assert last_store.load().status == "captured"
    [kept] = unfinished.list_recordings()
    assert kept.recording_id == first.recording_id
    assert kept.path.read_bytes() == b"RIFF-first"
    controller.shutdown()
    _ = app


def test_import_runtime_close_failure_keeps_successful_transcript(
    monkeypatch,
    tmp_path,
):
    controller, app = _make_controller()

    class _FakeTranscriber:
        def transcribe_batch(self, _source):
            return "successful transcript"

        def close(self):
            raise RuntimeError("close failed")

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )
    audio_path = tmp_path / "external.wav"
    audio_path.write_bytes(b"RIFF")

    result = controller.transcribe_audio_file(
        str(audio_path),
        settings_override=AppSettings(
            hotkey=FALLBACK_HOTKEY,
            model_size="cohere-transcribe-03-2026",
        ),
    )

    assert result == (True, "successful transcript")
    controller.shutdown()
    _ = app


def test_canceled_stale_transcription_result_is_ignored_during_new_recording(
    monkeypatch,
):
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(overlay=overlay)

    controller._active_request_token = 4
    controller._request_audio_by_token[4] = (
        b"wav-bytes",
        AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small"),
    )

    controller.start_recording()
    prior_state_count = len(overlay.states)

    controller._on_transcription_ready("old transcript", request_token=4)

    assert len(overlay.states) == prior_state_count
    assert overlay.states[-1][0] == "Listening"
    controller.shutdown()
    _ = app


def test_transcription_progress_updates_overlay_for_active_request():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._active_request_token = 7

    controller._on_transcription_progress_result(
        7,
        "ONNX runtime active on WebGPU.",
    )

    assert overlay.states[-1] == ("Processing", "ONNX runtime active on WebGPU.")
    assert overlay.state_kwargs[-1] == {"compact": False}

    state_count = len(overlay.states)
    controller._active_request_token = 8
    controller._on_transcription_progress_result(7, "stale")

    assert len(overlay.states) == state_count
    controller.shutdown()
    _ = app


def test_cancel_current_action_cancels_running_preload():
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._preload_future = _RunningFuture()
    terminated = []
    controller._terminate_preload_download_process = (  # type: ignore[method-assign]
        lambda force=False: terminated.append(force)
    )

    controller.cancel_current_action()

    assert controller._preload_cancel_requested is True
    # Forced: the user's cancel also ends the successor's wanted download.
    assert terminated == [True]
    assert overlay.states[-1][0] == "Processing"
    assert "Canceling model download" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_terminating_the_preload_download_hands_back_its_pipe_and_log():
    """The Models tab reaps those through `model_download_process_error`.

    This path reads no error message, so nothing reaped them: the reader
    thread, the stdout pipe and the spooled stderr file stayed with the
    process for the rest of the session, once per canceled preload download.
    """
    controller, app = _make_controller()
    released: list[object] = []
    process = SimpleNamespace(
        stdout=None, _stt_progress_reader=None, _stt_error_log=None
    )
    controller._set_preload_download_process(process, "")
    with (
        patch.object(
            controller_module, "terminate_model_download_process", lambda _p: None
        ),
        patch.object(
            controller_module,
            "release_model_download_process",
            released.append,
        ),
    ):
        controller._terminate_preload_download_process()

    assert released == [process]
    assert controller._preload_download_process is None
    controller.shutdown()
    _ = app


def test_download_model_for_preload_skips_when_cached(monkeypatch):
    controller, app = _make_controller()
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models",
        lambda _model_dir="": ["small"],
    )

    started = []
    monkeypatch.setattr(
        "stt_app.controller.subprocess.Popen",
        lambda *args, **kwargs: started.append(True),
    )

    controller._download_model_for_preload(settings)

    assert started == []
    controller.shutdown()
    _ = app


def test_download_model_for_preload_refuses_a_model_this_machine_cannot_run(
    monkeypatch,
):
    # Windows ARM64 has no CTranslate2: the startup/Save preload fetched the
    # whole Whisper model and only then failed to load it (review of 7aac63d).
    from stt_app import local_runtime_support

    controller, app = _make_controller()
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="large-v3")
    monkeypatch.setattr(
        local_runtime_support,
        "faster_whisper_unavailable_reason",
        lambda: "No CTranslate2 build for this machine.",
    )
    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models",
        lambda _model_dir="": [],
    )
    started = []
    monkeypatch.setattr(
        "stt_app.controller.start_model_download_process",
        lambda *args, **kwargs: started.append(args),
    )

    with pytest.raises(RuntimeError, match="No CTranslate2 build"):
        controller._download_model_for_preload(settings)

    assert started == []
    controller.shutdown()
    _ = app


def test_download_model_for_preload_can_be_canceled():
    controller, app = _make_controller()
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._preload_cancel_requested = True

    try:
        controller._download_model_for_preload(settings)
        raised = False
    except RuntimeError as exc:
        raised = "canceled" in str(exc).lower()

    assert raised is True
    controller.shutdown()
    _ = app


def test_download_model_for_preload_uses_cancellable_worker(monkeypatch):
    controller, app = _make_controller()
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    calls: list[tuple[str, str]] = []

    class _Process:
        returncode = 0

        def poll(self):
            return self.returncode

        def communicate(self):
            return "", ""

    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models",
        lambda _model_dir="": [],
    )
    monkeypatch.setattr(
        "stt_app.controller.start_model_download_process",
        lambda model_name, model_dir="": (
            calls.append((model_name, model_dir)) or _Process()
        ),
    )

    controller._download_model_for_preload(settings)

    assert calls == [("small", "")]
    controller.shutdown()
    _ = app


def test_a_fresh_install_downloads_the_default_model_and_never_substitutes(
    monkeypatch, tmp_path
):
    """First start, default settings, the default model not on this PC: the
    preload fetches exactly that model; offline, it is refused with the
    readable text and no other model is used."""
    from stt_app.config import DEFAULT_MODEL_SIZE
    from stt_app.controller import _preload_failure_text

    controller, app = _make_controller()
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_dir=str(tmp_path))
    assert settings.model_size == DEFAULT_MODEL_SIZE
    calls: list[tuple[str, str]] = []

    class _Process:
        returncode = 0

        def poll(self):
            return self.returncode

        def communicate(self):
            return "", ""

    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models",
        lambda _model_dir="": [],
    )
    monkeypatch.setattr(
        "stt_app.controller.start_model_download_process",
        lambda model_name, model_dir="": (
            calls.append((model_name, model_dir)) or _Process()
        ),
    )

    controller._download_model_for_preload(settings)

    assert calls == [(DEFAULT_MODEL_SIZE, str(tmp_path))]
    offline = replace(settings, offline_mode=True)
    controller._download_model_for_preload(offline)
    assert len(calls) == 1
    text = _preload_failure_text(offline, OSError("no snapshot"), None)
    assert "IBM Granite Speech 5.0 470M (~552 MB) is not on this PC" in text
    assert "No fallback model was used." in text
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# Cancel hotkey registration
# ---------------------------------------------------------------------------


def test_register_cancel_hotkey_success():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, cancel_hotkey="Ctrl+Alt+F12")
    manager = FakeHotkeyManager()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        cancel_hotkey_manager=manager,
    )

    ok = controller._register_cancel_hotkey()

    assert ok is True
    assert manager.calls[-1] == "Ctrl+Alt+F12"
    controller.shutdown()
    _ = app


def test_register_cancel_hotkey_failure_sets_notice():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, cancel_hotkey="Ctrl+Shift+X")
    manager = FakeHotkeyManager()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        cancel_hotkey_manager=manager,
    )

    ok = controller._register_cancel_hotkey()

    assert ok is False
    assert "Cancel hotkey registration failed" in (
        controller._cancel_hotkey_notice or ""
    )
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# Show-overlay hotkey registration
# ---------------------------------------------------------------------------


class _AcceptAllHotkeyManager(FakeHotkeyManager):
    def __init__(self):
        super().__init__()
        self.unregister_calls = 0

    def register(self, hotkey):
        self.calls.append(hotkey)

    def unregister(self):
        self.unregister_calls += 1


def test_register_show_overlay_hotkey_success_and_idle_detail():
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        show_overlay_hotkey="Ctrl+Alt+F11",
    )
    manager = _AcceptAllHotkeyManager()
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        show_overlay_hotkey_manager=manager,
        overlay=overlay,
    )

    ok = controller._register_show_overlay_hotkey()

    assert ok is True
    assert manager.calls[-1] == "Ctrl+Alt+F11"

    controller._hotkey_registration_ok = True
    controller._cancel_hotkey_registration_ok = True
    controller._show_overlay_hotkey_registration_ok = True
    controller._repaste_hotkey_registration_ok = True
    controller.show_idle_status()
    state, detail = overlay.states[-1]
    assert state == "Idle"
    assert "Overlay: Ctrl+Alt+F11" in detail
    controller.shutdown()
    _ = app


def test_register_show_overlay_hotkey_failure_sets_notice():
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        show_overlay_hotkey="Ctrl+Shift+X",
    )
    manager = FakeHotkeyManager()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        show_overlay_hotkey_manager=manager,
    )

    ok = controller._register_show_overlay_hotkey()

    assert ok is False
    assert "Show-overlay hotkey registration failed" in (
        controller._show_overlay_hotkey_notice or ""
    )
    controller.shutdown()
    _ = app


def test_register_show_overlay_hotkey_disabled_unregisters():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, show_overlay_hotkey="")
    manager = _AcceptAllHotkeyManager()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        show_overlay_hotkey_manager=manager,
    )

    ok = controller._register_show_overlay_hotkey()

    assert ok is True
    assert manager.calls == []
    assert manager.unregister_calls >= 1
    assert controller._show_overlay_hotkey_notice is None
    controller.shutdown()
    _ = app


def test_refresh_hotkey_registration_includes_show_overlay():
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        show_overlay_hotkey="Ctrl+Alt+F11",
    )
    manager = _AcceptAllHotkeyManager()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        show_overlay_hotkey_manager=manager,
    )

    controller.refresh_hotkey_registration()

    assert manager.calls[-1] == "Ctrl+Alt+F11"
    assert controller._show_overlay_hotkey_registration_ok is True
    controller.shutdown()
    _ = app


def test_shutdown_tells_every_remote_wait_to_give_up():
    """The flag the AssemblyAI poll and the Fun-ASR receive loop read."""
    from stt_app.transcriber.base import (
        reset_transcription_shutdown_for_tests,
        transcription_shutdown_requested,
    )

    controller, app = _make_controller()
    reset_transcription_shutdown_for_tests()
    try:
        assert transcription_shutdown_requested() is False
        controller.shutdown()
        assert transcription_shutdown_requested() is True
    finally:
        reset_transcription_shutdown_for_tests()
    _ = app


class _BusyAfterResumeHotkeyManager(FakeHotkeyManager):
    """Accepts every combination except the one another program took."""

    def __init__(self):
        super().__init__()
        self.busy = set()

    def register(self, hotkey):
        self.calls.append(hotkey)
        if "*" in self.busy or hotkey in self.busy:
            raise ValueError("blocked")

    def unregister(self):
        pass


def test_a_resume_that_substitutes_a_fallback_repaints_the_idle_line():
    """After a resume the preferred key belongs to another program: the line
    must name the fallback that fires, and stop naming it once the preferred
    key is taken back by a later refresh."""
    from stt_app.config import FALLBACK_HOTKEYS

    preferred = FALLBACK_HOTKEYS[0]
    manager = _BusyAfterResumeHotkeyManager()
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey=preferred)),
        hotkey_manager=manager,
        overlay=overlay,
    )
    # The startup registration, with every combination free.
    controller.refresh_hotkey_registration()
    assert controller._active_hotkey == preferred

    manager.busy = {preferred}
    painted = len(overlay.states)
    controller.refresh_hotkey_registration()

    assert controller._active_hotkey != preferred
    assert len(overlay.states) > painted, "the refresh repainted nothing"
    state, detail = overlay.states[-1]
    assert state == "Idle"
    assert controller._active_hotkey in detail
    assert "used by another program" in detail

    manager.busy = set()
    controller.refresh_hotkey_registration()

    assert controller._active_hotkey == preferred
    state, detail = overlay.states[-1]
    assert state == "Idle"
    assert preferred in detail
    assert "used by another program" not in detail
    controller.shutdown()
    _ = app


def test_a_resume_that_loses_every_hotkey_shows_the_error():
    manager = _BusyAfterResumeHotkeyManager()
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
        hotkey_manager=manager,
        overlay=overlay,
    )

    manager.busy = {"*"}
    controller.refresh_hotkey_registration()

    assert controller._hotkey_registration_ok is False
    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "every fallback" in detail
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# Re-paste hotkey registration and action
# ---------------------------------------------------------------------------


def test_register_repaste_hotkey_and_refresh():
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        repaste_hotkey="Ctrl+Alt+F9",
    )
    manager = _AcceptAllHotkeyManager()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        repaste_hotkey_manager=manager,
    )

    assert controller._register_repaste_hotkey() is True
    assert manager.calls[-1] == "Ctrl+Alt+F9"

    controller.refresh_hotkey_registration()
    assert controller._repaste_hotkey_registration_ok is True
    controller.shutdown()
    _ = app


def test_register_repaste_hotkey_disabled_unregisters():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, repaste_hotkey="")
    manager = _AcceptAllHotkeyManager()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        repaste_hotkey_manager=manager,
    )

    assert controller._register_repaste_hotkey() is True
    assert manager.calls == []
    assert manager.unregister_calls >= 1
    controller.shutdown()
    _ = app


def test_repaste_last_transcript_inserts_into_current_window(monkeypatch):
    """It pastes into the resolved caret window, never at "whatever is in front".

    The target used to be `None`, i.e. the live foreground -- and this action's
    main entry point is the tray menu, which must call `SetForegroundWindow` on
    our own hidden host window before it opens. So the paste aimed at that
    window, and reported success.
    """
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    controller, app = _make_controller(
        overlay=overlay,
        text_inserter=inserter,
        window_focus_helper=focus_helper,
    )
    beeps: list[bool] = []
    monkeypatch.setattr(controller, "_play_completion_beep", lambda: beeps.append(True))
    controller._last_transcript = "hello again"

    controller.repaste_last_transcript()

    assert inserter.calls[-1] == (
        "hello again",
        focus_helper.current_caret,
        "auto",
    )
    assert focus_helper.restore_calls[-1] == focus_helper.current
    state, detail = overlay.states[-1]
    assert state == "Done"
    assert detail == "hello again"
    assert beeps == [True]
    controller.shutdown()
    _ = app


def test_repaste_last_transcript_without_transcript_shows_error():
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    controller, app = _make_controller(overlay=overlay, text_inserter=inserter)

    controller.repaste_last_transcript()

    assert inserter.calls == []
    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "No transcript" in detail
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "flag", ["_recording_start_in_progress", "_recording_stop_in_progress"]
)
def test_repaste_is_refused_while_a_recording_starts_or_stops(flag):
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    controller, app = _make_controller(overlay=overlay, text_inserter=inserter)
    controller._last_transcript = "hello again"
    setattr(controller, flag, True)
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)

    controller.repaste_last_transcript()

    assert inserter.calls == []
    assert len(tray) == 1 and "recording" in tray[0].lower(), tray
    setattr(controller, flag, False)
    controller.shutdown()
    _ = app


def test_a_re_paste_that_fails_during_a_transcription_reports_through_the_tray(
    monkeypatch,
):
    """Allowed while a result is pending, so its failure must not paint.

    The inserter's own error arm paints "Error" with the text and an Insert
    action; over "Processing" that would claim the pending job failed, and
    the job's own result would overwrite it a moment later. The failure
    reaches the tray instead, with the text the inserter reported.
    """
    clipboard_text: list[str] = []

    class _Clipboard:
        def setText(self, text):
            clipboard_text.append(text)

    monkeypatch.setattr(clipboard_copy, "_writer", _Clipboard().setText)
    overlay = FakeOverlay()
    inserter = FakeTextInserter(should_fail=True)
    controller, app = _make_controller(overlay=overlay, text_inserter=inserter)
    beeps: list[bool] = []
    monkeypatch.setattr(controller, "_play_completion_beep", lambda: beeps.append(True))
    controller._last_transcript = "hello again"
    controller._active_request_token = 7
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    painted_before = list(overlay.states)

    controller.repaste_last_transcript()

    assert [call[0] for call in inserter.calls] == ["hello again"]
    assert overlay.states == painted_before
    assert tray == ["failed insert Transcript copied to clipboard."]
    assert clipboard_text == ["hello again"]
    assert beeps == []
    controller._active_request_token = None
    controller.shutdown()
    _ = app


def _controller_with_a_retryable_failure_and_a_job_in_flight(overlay):
    store = _StoreWithIds("rec-W")
    controller, app = _make_controller(overlay=overlay, last_recording_store=store)
    controller._executor = ImmediateExecutor()
    submitted: list[int] = []
    controller._transcribe_worker = (  # type: ignore[method-assign]
        lambda token, _wav, _snapshot, job=None: submitted.append(token)
    )
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(5, settings, "batch")
    controller._active_request_token = 5
    controller._last_failed_wav_bytes = b"wav-W"
    controller._last_failed_recording_id = "rec-W"
    return controller, app, store, submitted


@pytest.mark.parametrize(
    "microphone", ["capture open", "start in progress", "stop in progress"]
)
def test_retry_last_transcription_blocked_while_the_microphone_is_open(microphone):
    """A retry stops the running transcription and paints "Processing"; from
    the tray while the microphone was open it did both over a live recording
    (wave 15): "Listening" was replaced although the capture kept running,
    and the transcription the recording was about to queue behind was
    stopped. The refusal reaches the tray, as the re-paste's does."""
    overlay = FakeOverlay()
    controller, app, store, submitted = (
        _controller_with_a_retryable_failure_and_a_job_in_flight(overlay)
    )
    if microphone == "capture open":
        controller._audio_capture = FakeCapture()
    elif microphone == "start in progress":
        controller._recording_start_in_progress = True
    else:
        controller._recording_stop_in_progress = True
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    painted = list(overlay.states)

    assert controller.retry_last_transcription() is False

    assert overlay.states == painted, overlay.states[len(painted) :]
    assert submitted == []
    assert controller._jobs[5].aborting is False
    assert controller._active_request_token == 5
    assert store.transcribing_ids == []
    assert controller._last_failed_wav_bytes == b"wav-W"
    assert tray == [
        ("Finish the current recording before retrying the last failed transcription.")
    ]
    controller._recording_start_in_progress = False
    controller._recording_stop_in_progress = False
    controller.shutdown()
    _ = app


def test_retry_last_transcription_proceeds_beside_another_recordings_job_when_the_microphone_is_closed():
    """The guard is the microphone's, not the transcription's: with the
    microphone closed a retry submits the failed bytes even though a job is in
    flight. That job is not the slot's recording (no request audio of the
    slot's), so the retry leaves it running: it used to stop whatever held the
    overlay's token, which diverted the newest dictation to history only
    (review round 2, 2026-10-17; `docs/agents/controller-and-jobs.md`)."""
    overlay = FakeOverlay()
    controller, app, store, submitted = (
        _controller_with_a_retryable_failure_and_a_job_in_flight(overlay)
    )

    assert controller.retry_last_transcription() is True

    assert controller._jobs[5].aborting is False
    retry_token = controller._active_request_token
    assert retry_token != 5 and submitted == [retry_token]
    assert store.transcribing_ids == ["rec-W"]
    assert overlay.states[-1] == (
        "Processing",
        "Retrying transcription with current settings...",
    )
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# Completion tone
# ---------------------------------------------------------------------------


class _ImmediateThread:
    def __init__(self, target=None, args=(), **_kwargs):
        self._target = target
        self._args = args

    def start(self):
        if self._target is not None:
            self._target(*self._args)


def test_completion_beep_disabled_by_default_is_silent(monkeypatch):
    controller, app = _make_controller()
    tones: list[str] = []
    monkeypatch.setattr(controller, "_play_tone", lambda tone: tones.append(tone))

    controller._play_completion_beep()

    assert tones == []
    controller.shutdown()
    _ = app


def test_completion_beep_enabled_plays_selected_tone(monkeypatch):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        completion_beep_enabled=True,
        completion_beep_tone="high",
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
    )
    tones: list[str] = []
    monkeypatch.setattr(controller, "_play_tone", lambda tone: tones.append(tone))
    monkeypatch.setattr("stt_app.controller.threading.Thread", _ImmediateThread)

    controller._play_completion_beep()

    assert tones == ["high"]
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# _on_stream_focus_poll early-return paths
# ---------------------------------------------------------------------------


def test_focus_poll_exits_early_when_not_streaming():
    controller, app = _make_controller()
    controller._streaming_recording = False
    # Should not raise
    controller._on_stream_focus_poll()
    controller.shutdown()
    _ = app


def test_focus_poll_exits_early_when_already_aborted():
    controller, app = _make_controller()
    controller._streaming_recording = True
    controller._stream_abort_requested = True
    # Should not trigger another abort
    controller._on_stream_focus_poll()
    controller.shutdown()
    _ = app


def test_the_preferred_hotkey_is_reclaimed_once_it_is_free():
    """Another program holding the hotkey is temporary. The app keeps the
    user's choice, runs on a fallback, and takes the real one back on its own
    instead of leaving them on a substitute forever."""
    from stt_app.config import DEFAULT_HOTKEY, FALLBACK_HOTKEYS

    class BusyThenFree:
        def __init__(self):
            self.calls = []
            self.preferred_free = False

        def register(self, hotkey):
            self.calls.append(hotkey)
            if hotkey == DEFAULT_HOTKEY and not self.preferred_free:
                raise ValueError("already registered by another program")

        def unregister(self):
            pass

    manager = BusyThenFree()
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey=DEFAULT_HOTKEY)),
        hotkey_manager=manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=overlay,
    )

    assert controller._register_hotkey_with_fallback() is True
    assert controller._active_hotkey == FALLBACK_HOTKEYS[0]
    assert controller.settings.hotkey == DEFAULT_HOTKEY, "the choice must survive"
    assert controller._hotkey_reclaim_timer.isActive()

    # The other program exits; the next tick should take the hotkey back.
    manager.preferred_free = True
    controller._reclaim_preferred_hotkey()

    assert controller._active_hotkey == DEFAULT_HOTKEY
    assert controller._hotkey_notice is None
    assert not controller._hotkey_reclaim_timer.isActive()
    controller.shutdown()
    _ = app


def test_a_slow_streaming_handshake_does_not_block_the_qt_thread(monkeypatch):
    """Pressing the hotkey must not freeze the UI while a provider connects.

    Deepgram waits up to 8 s for its socket and the AssemblyAI SDK connects
    synchronously. Called on the Qt thread that froze the overlay, the tray and
    the settings dialog for the whole handshake.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    release_connect = threading.Event()
    connect_entered = threading.Event()

    def slow_transcriber(_s, **kw):
        transcriber = FakeStreamingTranscriber()

        def slow_start(on_partial=None, on_error=None):
            connect_entered.set()
            assert release_connect.wait(timeout=30), "connect was never released"

        transcriber.start_stream = slow_start
        return transcriber

    monkeypatch.setattr("stt_app.controller.create_transcriber", slow_transcriber)
    # Without this the test opens the real microphone: CI runners have no
    # capture device, and locally it switches the developer's mic on
    # mid-suite.
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    try:
        started = time.monotonic()
        controller.start_recording()
        elapsed = time.monotonic() - started

        assert connect_entered.wait(timeout=10), "the handshake never started"
        assert elapsed < 2.0, (
            f"start_recording blocked the Qt thread for {elapsed:.1f}s"
        )
        # The microphone is already open, so the user can talk immediately.
        assert controller._audio_capture is not None
        assert controller._streaming_recording is True
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


def test_audio_recorded_while_connecting_is_delivered_in_order(monkeypatch):
    """Speech during the handshake must reach the provider, not be dropped.

    The microphone is opened before the provider is ready precisely so the
    first words survive; that only helps if the buffered audio is handed over
    afterwards, in the order it was recorded.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    release_connect = threading.Event()
    connect_entered = threading.Event()
    pushed = []

    def slow_transcriber(_s, **kw):
        transcriber = FakeStreamingTranscriber()

        def slow_start(on_partial=None, on_error=None):
            connect_entered.set()
            assert release_connect.wait(timeout=30)

        transcriber.start_stream = slow_start
        # The flush passes a wait budget (`block_timeout_s`), so the
        # replacement has to accept the keyword the interface declares.
        transcriber.push_audio_chunk = lambda chunk, *, block_timeout_s=None: (
            pushed.append(chunk)
        )
        return transcriber

    monkeypatch.setattr("stt_app.controller.create_transcriber", slow_transcriber)
    # Without this the test opens the real microphone: CI runners have no
    # capture device, and locally it switches the developer's mic on
    # mid-suite.
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    try:
        controller.start_recording()
        assert connect_entered.wait(timeout=10)

        for index in range(4):
            controller._on_stream_audio_chunk(bytes([index]) * 8)
        assert pushed == [], "audio reached the provider before it was connected"

        release_connect.set()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and len(pushed) < 4:
            app.processEvents()
            time.sleep(0.01)

        assert pushed == [bytes([index]) * 8 for index in range(4)]

        # And once connected, later chunks go straight through in order.
        controller._on_stream_audio_chunk(b"\x09" * 8)
        assert pushed[-1] == b"\x09" * 8
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


def _pump_until(app, predicate, timeout=10.0):
    """Drive the Qt event loop until `predicate` holds. Returns its value."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not predicate():
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    return predicate()


class _HandshakeRecorder(FakeStreamingTranscriber):
    """A provider whose handshake blocks and whose transcript is what it got.

    `stop_stream` returning the audio it was handed is what makes "the
    buffered audio was thrown away" visible as an empty transcript instead of
    as an assertion about an internal list.
    """

    def __init__(
        self,
        release_connect,
        connect_entered,
        release_stop=None,
        connect_error=None,
        push_error=None,
        hold_first_push=None,
        stop_error=None,
    ):
        super().__init__()
        self._release_connect = release_connect
        self._connect_entered = connect_entered
        self._release_stop = release_stop
        self._connect_error = connect_error
        self._push_error = push_error
        self._hold_first_push = hold_first_push
        self._stop_error = stop_error
        self.pushed: list[bytes] = []

    def start_stream(self, on_partial=None, on_error=None):
        # Registered before the wait, as a real provider registers its
        # callbacks under its lock before it connects.
        self.on_partial = on_partial
        self.on_error = on_error
        self._connect_entered.set()
        assert self._release_connect.wait(timeout=30), "connect was never released"
        if self._connect_error is not None:
            raise self._connect_error
        self.started = True

    def push_audio_chunk(self, chunk, *, block_timeout_s=None):
        if self._push_error is not None:
            raise self._push_error
        self.pushed.append(bytes(chunk))
        if self._hold_first_push is not None and len(self.pushed) == 1:
            # A sender that stopped draining: the push waits its whole
            # budget, and the budget here is the test's release.
            assert self._hold_first_push.wait(timeout=30), (
                "the held push was never released"
            )

    def stop_stream(self):
        self.stopped = True
        if not self.started:
            # What every real provider answers for a session that was
            # never published: the handshake raised, so there is nothing
            # to stop. A fake that returned text here would hide the
            # second report the S2 test below is about.
            raise TranscriptionError("Streaming session is not active")
        if self._release_stop is not None:
            assert self._release_stop.wait(timeout=30), "stop was never released"
        if self._stop_error is not None:
            # A provider whose socket died with no text to hand back
            # raises the failure it recorded (Deepgram and AssemblyAI both).
            raise self._stop_error
        return " ".join(f"word{chunk[0]}" for chunk in self.pushed)


def _streaming_controller_with_a_blocked_handshake(
    monkeypatch,
    *,
    release_stop=None,
    connect_error=None,
    push_error=None,
    hold_first_push=None,
    stop_error=None,
):
    """One live streaming session whose provider is still connecting."""
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    release_connect = threading.Event()
    connect_entered = threading.Event()
    made: list[_HandshakeRecorder] = []

    def _factory(_settings, **_kwargs):
        transcriber = _HandshakeRecorder(
            release_connect,
            connect_entered,
            release_stop=release_stop,
            connect_error=connect_error,
            push_error=push_error,
            hold_first_push=hold_first_push,
            stop_error=stop_error,
        )
        made.append(transcriber)
        return transcriber

    monkeypatch.setattr("stt_app.controller.create_transcriber", _factory)
    # Without this the test opens the real microphone: CI runners have no
    # capture device, and locally it switches the developer's mic on
    # mid-suite.
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    # The shared fake has no `load`; the controller catches the AttributeError
    # and logs a traceback for it on every delivery, which would bury the
    # failure these tests are about in unrelated ERROR output.
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        last_recording_store=recordings,
    )
    controller.start_recording()
    assert connect_entered.wait(timeout=10), "the handshake never started"
    transcriber = made[0]
    for index in range(1, 5):
        controller._on_stream_audio_chunk(bytes([index]) * 8)
    assert transcriber.pushed == [], "audio reached the provider before it connected"
    return controller, app, overlay, recordings, transcriber, release_connect


def test_a_six_second_preconnect_buffer_reaches_deepgram_intact(monkeypatch):
    """Six seconds of buffered speech against a smaller send queue.

    `STREAMING_PRECONNECT_BUFFER_MAX_BYTES` is sized at 62.5 s of audio
    because Deepgram's handshake may take up to 8 s, but the provider's send
    queue held 32 chunks -- 3.2 s -- when this was found; it now holds a
    capture buffer's worth (about 23 s), which is still less than the 62.5 s,
    so the bound is pinned at 32 here to keep the flush's wait under test.
    `_flush_preconnect_buffer` handed the
    buffer over in a bare loop of `put_nowait` calls: measured, 33 pushes
    complete in about 45 us, roughly a hundredth of CPython's 5 ms thread
    switch interval, so the sender thread is not slow, it is never scheduled
    during the burst at all. Chunk 33 was rejected and the whole dictation
    failed with "the connection cannot keep up with microphone audio" -- on a
    socket that had just opened successfully, and without the user needing to
    have said anything, since every 100 ms block is buffered unconditionally.

    The flush runs on the connect worker thread, which is allowed to block, so
    it now waits for room per chunk instead of bursting.
    """
    from stt_app.transcriber.deepgram_provider import DeepgramTranscriber

    _FakeWebSocketApp.instances = []
    _FakeWebSocketApp.finalize_message = None
    release_connect = threading.Event()
    connect_entered = threading.Event()
    binary_frames: list[int] = []

    class _SlowConnectWebSocket(_FakeWebSocketApp):
        def run_forever(self):
            connect_entered.set()
            assert release_connect.wait(timeout=30), "connect was never released"
            self.on_open(self)

        def send(self, payload, opcode=None):
            if opcode == _FakeABNF.OPCODE_BINARY:
                binary_frames.append(len(payload))
                return None
            return _FakeWebSocketApp.send(self, payload, opcode)

    class _SlowConnectModule:
        ABNF = _FakeABNF
        WebSocketApp = _SlowConnectWebSocket

    monkeypatch.setattr(
        "stt_app.transcriber.deepgram_provider._STREAM_AUDIO_QUEUE_MAX_CHUNKS", 32
    )
    transcriber = DeepgramTranscriber(api_key="key")
    monkeypatch.setattr(
        transcriber, "_get_websocket_module", lambda: _SlowConnectModule
    )
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", engine="deepgram")
        ),
        overlay=overlay,
        last_recording_store=recordings,
    )
    # One real 100 ms block at 16 kHz mono 16-bit, the size `AudioCapture`
    # delivers: 60 of them are 6.0 s, inside Deepgram's own 8 s budget.
    chunk = bytes(3200)
    try:
        controller.start_recording()
        assert connect_entered.wait(timeout=10), "the handshake never started"
        for _ in range(60):
            controller._on_stream_audio_chunk(chunk)
        with controller._stream_preconnect_lock:
            buffered = len(controller._stream_preconnect_chunks or [])
        assert buffered == 60, f"only {buffered} chunks were buffered"

        release_connect.set()
        connect_thread = controller._stream_connect_thread
        assert connect_thread is not None
        connect_thread.join(timeout=30)
        assert connect_thread.is_alive() is False, "the flush never finished"
        # The sender is the provider's own thread, so this waits without
        # pumping Qt -- the capture watchdog must not fire mid-test.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and len(binary_frames) < 60:
            time.sleep(0.005)

        assert len(binary_frames) == 60, (
            f"the socket saw {len(binary_frames)} of 60 buffered chunks"
        )
        assert set(binary_frames) == {3200}
        assert controller._stream_chunk_error_reported is False
        _pump_until(app, lambda: False, timeout=0.3)
        assert overlay.state == "Listening", f"{overlay.state}: {overlay.detail}"
    finally:
        release_connect.set()
        controller.shutdown()
        try:
            transcriber.abort_stream()
        except Exception:
            pass
    _ = app


def test_only_the_preconnect_flush_asks_the_provider_to_wait(monkeypatch):
    """The wait budget is the flush's, never the PortAudio callback's.

    `_on_stream_audio_chunk` runs on the PortAudio callback thread, which must
    not block on anything, so it passes no budget and a bounded provider queue
    keeps failing fast there. `_flush_preconnect_buffer` runs on the connect
    worker and passes `STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S`. Handing both
    the budget would put a multi-second wait on the real-time audio thread;
    handing neither is the defect this fixes -- so the two are pinned apart.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
    )
    release_connect = threading.Event()
    connect_entered = threading.Event()
    made: list[FakeStreamingTranscriber] = []

    class _BlockedHandshake(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            connect_entered.set()
            assert release_connect.wait(timeout=30)
            self.started = True

    def _factory(_settings, **_kwargs):
        transcriber = _BlockedHandshake()
        made.append(transcriber)
        return transcriber

    monkeypatch.setattr("stt_app.controller.create_transcriber", _factory)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=FakeOverlay(),
    )
    try:
        controller.start_recording()
        assert connect_entered.wait(timeout=10), "the handshake never started"
        transcriber = made[0]
        controller._on_stream_audio_chunk(b"\x01" * 8)  # buffered, not pushed
        assert transcriber.push_timeouts == []

        release_connect.set()
        connect_thread = controller._stream_connect_thread
        assert connect_thread is not None
        connect_thread.join(timeout=10)
        assert transcriber.push_timeouts == [
            STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S
        ], "the flush did not hand the provider a wait budget"

        # The session is connected now, so the next block goes straight
        # through on the callback thread.
        controller._on_stream_audio_chunk(b"\x02" * 8)
        assert transcriber.push_timeouts[-1] is None, (
            "the PortAudio callback was given a wait budget"
        )
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


def test_a_cancel_stops_the_flush_between_chunks(monkeypatch):
    """Waiting means the flush can outlive the session that started it.

    Before the per-chunk wait budget the flush emptied its list in
    microseconds, so a cancel landing inside it was not worth checking for.
    Now each chunk may wait seconds, and the transcriber is a shared cached
    object that a newer session can already own -- so a flush that keeps going
    spends the whole budget per remaining chunk pushing a cancelled
    dictation's audio, possibly into somebody else's stream.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
    )
    release_connect = threading.Event()
    connect_entered = threading.Event()
    first_push = threading.Event()
    resume_flush = threading.Event()
    made: list[FakeStreamingTranscriber] = []

    class _PausingOnFirstChunk(FakeStreamingTranscriber):
        def __init__(self):
            super().__init__()
            self.pushed: list[bytes] = []

        def start_stream(self, on_partial=None, on_error=None):
            connect_entered.set()
            assert release_connect.wait(timeout=30)
            self.started = True

        def push_audio_chunk(self, chunk, *, block_timeout_s=None):
            self.pushed.append(bytes(chunk))
            if len(self.pushed) == 1:
                first_push.set()
                assert resume_flush.wait(timeout=30), "the flush was never resumed"

    def _factory(_settings, **_kwargs):
        transcriber = _PausingOnFirstChunk()
        made.append(transcriber)
        return transcriber

    monkeypatch.setattr("stt_app.controller.create_transcriber", _factory)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=FakeOverlay(),
    )
    try:
        controller.start_recording()
        assert connect_entered.wait(timeout=10), "the handshake never started"
        transcriber = made[0]
        for index in range(1, 6):
            controller._on_stream_audio_chunk(bytes([index]) * 8)

        release_connect.set()
        connect_thread = controller._stream_connect_thread
        assert connect_thread is not None
        assert first_push.wait(timeout=10), "the flush never started pushing"

        controller.cancel_current_action()  # the cancel hotkey, mid-flush
        resume_flush.set()
        connect_thread.join(timeout=10)

        assert connect_thread.is_alive() is False
        assert transcriber.pushed == [b"\x01" * 8], (
            f"the flush pushed {len(transcriber.pushed)} chunks past the cancel"
        )
    finally:
        release_connect.set()
        resume_flush.set()
        controller.shutdown()
    _ = app


def test_a_stop_during_the_handshake_still_delivers_the_buffered_audio(monkeypatch):
    """The mirror image of the test above: the stop comes first.

    A stop ends a dictation; it does not retire the session that is being
    finalized. `_submit_stream_finalize` used to conflate the two -- it handed
    the connect thread to the finalize job and in the same breath bumped
    `_stream_connect_generation` and set `_stream_preconnect_chunks` to None,
    so the connect thread's own `_flush_preconnect_buffer` failed its
    generation check and pushed nothing. The finalize worker then joined that
    thread and called `stop_stream()` on a provider that had been handed no
    audio at all. The empty transcript that came back is not an error branch
    but the silent-success one: "Done / No speech detected", the recording
    marked completed and, with both retention settings at their default off,
    deleted. Measured on the real Deepgram provider with a fake socket: 20
    buffered chunks, 0 binary frames sent.
    """
    (
        controller,
        app,
        overlay,
        recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(monkeypatch)
    delivered: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: delivered.append((token, text))
    )
    try:
        controller.stop_recording()  # the hotkey stop, handshake still open
        release_connect.set()  # the socket opens a moment later

        _pump_until(app, lambda: bool(delivered))

        assert transcriber.pushed == [bytes([index]) * 8 for index in range(1, 5)]
        assert delivered, "the finalize never delivered a result"
        assert delivered[0][1] == "word1 word2 word3 word4"
        # The failure mode is a *success* state, so assert against that exact
        # wording rather than only against the absence of an error.
        assert (overlay.state, overlay.detail) != ("Done", "No speech detected.")
        assert recordings.completed == 1, "a real transcript completes the recording"
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


def test_an_abort_during_the_handshake_still_drops_the_buffered_audio(monkeypatch):
    """Cancel means the audio goes; only the stop had to change.

    The abort and capture-failure paths retire the generation on purpose: the
    session is being abandoned, and handing its audio to a provider nobody is
    listening to would be the defect. This pins that the stop's fix did not
    widen "the flush survives a stop" into "the flush survives anything".
    """
    (
        controller,
        app,
        _overlay,
        _recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(monkeypatch)
    try:
        controller.cancel_current_action()  # the cancel hotkey
        release_connect.set()

        # The flush runs on the connect thread; wait for that thread to finish
        # rather than for a timeout to expire.
        thread = controller._stream_connect_thread
        if thread is not None:
            thread.join(timeout=10)
        _pump_until(app, lambda: False, timeout=0.2)

        assert transcriber.pushed == [], (
            f"a canceled session pushed {len(transcriber.pushed)} chunks"
        )
        assert controller._stream_preconnect_chunks is None
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


def test_a_handshake_that_fails_after_a_stop_is_reported_once_with_its_cause(
    monkeypatch,
):
    """The stop came first; then the socket answered that the key is invalid.

    With the generation kept across the stop, the connect thread's failure
    signal passes `_on_stream_connect_finished`'s generation check while the
    finalize is in flight. Its `not ok` arm routed the failure to
    `_on_stream_runtime_failed`, which tore the session down and painted the
    cause -- and the finalize worker, having joined the dead handshake, then
    called `stop_stream()` on a provider that had never started. That refusal
    arrived as a second report for the same dictation: a second Error painted
    over the first, "Streaming session is not active" in place of the cause
    the user has to fix, and a second failure mark on the recording. One
    dictation gets one report, and it names the handshake's own error; the
    finalize worker is the one that delivers it, because the join orders the
    handshake's outcome ahead of it.
    """
    (
        controller,
        app,
        overlay,
        recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(
        monkeypatch, connect_error=TranscriptionError("Invalid API key.")
    )
    background: list[str] = []
    controller.background_transcription_failed.connect(background.append)
    try:
        controller.stop_recording()
        assert (overlay.state, overlay.detail) == (
            "Processing",
            "Finalizing streaming transcript...",
        )
        release_connect.set()  # the provider now refuses the handshake

        assert _pump_until(app, lambda: not controller._jobs), (
            "the finalize never finished"
        )
        # Whatever a second reporter queued lands within this window.
        _pump_until(app, lambda: False, timeout=0.3)

        errors = [detail for state, detail in overlay.states if state == "Error"]
        assert len(errors) == 1, errors
        assert errors[0].startswith("Invalid API key."), errors[0]
        assert "not active" not in errors[0]
        assert overlay.state == "Error"
        assert background == [], "the finalize was reported as a background job"
        assert recordings.failed == ["Invalid API key."]
        # The recording the stop persisted is kept for a retry, never
        # completed (which, with retention off, would delete it).
        assert recordings.saved and recordings.completed == 0
        assert controller._streaming_recording is False
        assert controller._active_request_token is None
        assert transcriber.pushed == []
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


def test_a_flush_that_fails_after_a_stop_is_reported_once_and_ends_the_session(
    monkeypatch,
):
    """The other arm of the same record: the socket opened, the audio did not.

    A push that fails while the buffered audio is handed over is recorded on
    the connect thread like a handshake that raised, and the finalize worker
    reports it the same way -- once, naming the push failure. What differs is
    the provider's state: its session is published by then, and every
    provider refuses a second one, so the worker tears it down before it
    reports. Before this the connect signal reported the failure, and the
    worker's `stop_stream()` on the same session then delivered whatever the
    provider had heard as a second, competing result for the same dictation.
    """
    (
        controller,
        app,
        overlay,
        recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(
        monkeypatch, push_error=RuntimeError("socket closed")
    )
    background: list[str] = []
    controller.background_transcription_failed.connect(background.append)
    delivered: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: delivered.append((token, text))
    )
    try:
        controller.stop_recording()
        release_connect.set()  # the socket opens; the first push fails

        assert _pump_until(app, lambda: not controller._jobs), (
            "the finalize never finished"
        )
        _pump_until(app, lambda: False, timeout=0.3)

        errors = [detail for state, detail in overlay.states if state == "Error"]
        assert len(errors) == 1, errors
        assert errors[0].startswith("Streaming chunk push failed: socket closed"), (
            errors[0]
        )
        assert delivered == [], "the failed session was also delivered as text"
        assert background == []
        assert recordings.failed == ["Streaming chunk push failed: socket closed"]
        assert recordings.saved and recordings.completed == 0
        assert transcriber.aborted is True, "the published session was left open"
        assert controller._streaming_recording is False
        assert controller._active_request_token is None
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "stop_error",
    [
        pytest.param(None, id="the provider still hands back its text"),
        pytest.param(
            TranscriptionError("Deepgram streaming failed: the socket died"),
            id="the provider raises the failure it recorded",
        ),
    ],
)
def test_a_runtime_failure_during_a_pending_finalize_is_the_finalizes_to_report(
    monkeypatch, stop_error
):
    """The socket died after the stop, while the finalize worker owned it.

    A live session's `on_error` is not retired by the stop: the provider
    keeps the callback wired until its own `stop_stream()` takes the lock,
    and before that the finalize worker is still queued or still joining
    the flush. The runtime failure then passed both of
    `_on_stream_runtime_failed`'s gates -- the token is the live session's
    and `_streaming_recording` is True until the result is delivered --
    and `_on_transcription_failed` painted Error, marked the recording
    failed and reset the session under the worker. The worker's own
    `stop_stream()` then delivered its transcript as a second, competing
    success (Done painted over Error, both marks on one recording) or its
    own failure as a second Error. The finalize is the one reporter: every
    provider's `stop_stream()` answers a dead socket with the text it has
    or, having none, with the failure it recorded.
    """
    release_stop = threading.Event()
    (
        controller,
        app,
        overlay,
        recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(
        monkeypatch, release_stop=release_stop, stop_error=stop_error
    )
    delivered: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: delivered.append((token, text))
    )
    try:
        release_connect.set()
        assert _pump_until(app, lambda: len(transcriber.pushed) == 4), (
            "the buffered audio never reached the provider"
        )
        controller.stop_recording()
        assert _pump_until(app, lambda: transcriber.stopped), (
            "the finalize never reached stop_stream()"
        )
        assert controller._stream_finalize_pending is True

        # The provider's own callback, fired while its stop is in flight.
        transcriber.on_error("the socket died")

        assert (overlay.state, overlay.detail) == (
            "Processing",
            "Finalizing streaming transcript...",
        ), overlay.states
        assert recordings.failed == []
        assert controller._stream_finalize_pending is True
        assert controller._streaming_recording is True

        release_stop.set()
        assert _pump_until(app, lambda: not controller._jobs), (
            "the finalize never finished"
        )
        _pump_until(app, lambda: False, timeout=0.3)

        errors = [detail for state, detail in overlay.states if state == "Error"]
        if stop_error is None:
            assert errors == [], errors
            assert delivered == [(1, "word1 word2 word3 word4")]
            assert overlay.state == "Done"
            assert recordings.failed == []
            assert recordings.completed == 1
        else:
            assert len(errors) == 1, errors
            assert errors[0].startswith(str(stop_error)), errors[0]
            assert delivered == []
            assert recordings.failed == [str(stop_error)]
            assert recordings.saved and recordings.completed == 0
        assert controller._streaming_recording is False
        assert controller._active_request_token is None
    finally:
        release_connect.set()
        release_stop.set()
        controller.shutdown()
    _ = app


def test_a_flush_the_finalize_outlives_ends_in_a_reported_failure(monkeypatch):
    """Past the join bound the stop used to run beside the flush, silently.

    The finalize joins the connect thread for `STREAMING_CONNECT_JOIN_TIMEOUT_S`
    and then went on to `stop_stream()` while that thread was still handing
    over the buffered audio -- so the provider was stopped with part of the
    recording never sent, answered with the text it had, and the dictation
    ended in "Done" with a transcript missing speech the user had recorded
    before the stop, the only trace a warning in the log. A session whose
    audio the provider did not take within the bound is a failed session:
    the stream is aborted, the failure names the bound, the recording is
    kept for Retry, and the retired flush pushes nothing more.
    """
    monkeypatch.setattr("stt_app.controller.STREAMING_CONNECT_JOIN_TIMEOUT_S", 0.05)
    hold_first_push = threading.Event()
    (
        controller,
        app,
        overlay,
        recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(
        monkeypatch, hold_first_push=hold_first_push
    )
    delivered: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: delivered.append((token, text))
    )
    background: list[str] = []
    controller.background_transcription_failed.connect(background.append)
    try:
        connect_thread = controller._stream_connect_thread
        release_connect.set()  # the socket opens; the first push then hangs
        assert _pump_until(app, lambda: len(transcriber.pushed) == 1), (
            "the flush never started"
        )
        controller.stop_recording()

        assert _pump_until(app, lambda: not controller._jobs), (
            "the finalize never finished"
        )
        _pump_until(app, lambda: False, timeout=0.3)

        errors = [detail for state, detail in overlay.states if state == "Error"]
        assert len(errors) == 1, errors
        assert errors[0].startswith(
            "The speech service was still connecting or still taking the "
            "recorded audio 0.05 s after the stop"
        ), errors[0]
        assert "incomplete" in errors[0]
        assert delivered == [], "the short transcript was delivered as Done"
        assert background == []
        assert transcriber.aborted is True, "the stalled session was left open"
        assert controller._transcriber_runtime_lock.locked(), (
            "the stalled flush still calls the shared provider"
        )
        assert len(recordings.failed) == 1 and recordings.failed[0].startswith(
            "The speech service was still"
        ), recordings.failed
        assert recordings.saved and recordings.completed == 0
        # A finalize failure keeps the recording as the last recording file,
        # and the guidance names the road to it.
        assert "Settings -> Import Audio -> Use last recording" in errors[0], errors[0]
        assert controller._streaming_recording is False
        assert controller._active_request_token is None

        hold_first_push.set()
        connect_thread.join(timeout=5)
        assert not connect_thread.is_alive()
        assert transcriber.pushed == [b"\x01" * 8], (
            "the retired flush went on pushing into the aborted session"
        )
        assert not controller._transcriber_runtime_lock.locked()
    finally:
        release_connect.set()
        hold_first_push.set()
        controller.shutdown()
    _ = app


def test_cancel_a_queued_finalize_keeps_its_provider_until_the_flush_returns(
    monkeypatch,
):
    hold_first_push = threading.Event()
    controller, app, _, _, transcriber, release_connect = (
        _streaming_controller_with_a_blocked_handshake(
            monkeypatch, hold_first_push=hold_first_push
        )
    )
    release_worker = threading.Event()
    worker_started = threading.Event()

    def hold_worker():
        worker_started.set()
        assert release_worker.wait(5)

    worker = controller._executor.submit(hold_worker)
    connect_thread = controller._stream_connect_thread
    try:
        assert worker_started.wait(3)
        release_connect.set()
        assert _pump_until(app, lambda: len(transcriber.pushed) == 1)
        controller.stop_recording()
        token = controller._active_request_token
        job = controller._jobs[token]
        controller.cancel_queued_transcription(token)

        assert job.future.cancelled()
        assert token not in controller._jobs
        assert controller._transcriber_runtime_lock.locked()
        assert not transcriber.aborted, "abort raced the older provider call"

        hold_first_push.set()
        connect_thread.join(timeout=3)
        assert not connect_thread.is_alive()
        assert transcriber.aborted
        assert transcriber.pushed == [b"\x01" * 8]
        assert not controller._transcriber_runtime_lock.locked()
    finally:
        release_worker.set()
        release_connect.set()
        hold_first_push.set()
        connect_thread.join(timeout=3)
        worker.result(timeout=3)
        controller.shutdown()


@pytest.mark.parametrize("ending", ["quit", "cancel-live", "cancel-finalize"])
def test_a_preconnect_flush_stops_before_slow_retirement_cleanup(monkeypatch, ending):
    release_push = threading.Event()
    controller, app, _, _, transcriber, release_connect = (
        _streaming_controller_with_a_blocked_handshake(
            monkeypatch, hold_first_push=release_push
        )
    )
    connect_thread = controller._stream_connect_thread

    def slow_cleanup(*_args, **_kwargs):
        # Let the handshake worker resume between the stop decision and the
        # end of the synchronous clipboard or recording-store cleanup.
        release_push.set()
        connect_thread.join(timeout=5)
        assert not connect_thread.is_alive()

    try:
        release_connect.set()
        assert _pump_until(app, lambda: len(transcriber.pushed) == 1)
        if ending == "quit":
            monkeypatch.setattr(
                controller, "_flush_pending_clipboard_restore", slow_cleanup
            )
            controller.shutdown()
        else:
            if ending == "cancel-finalize":
                controller.stop_recording()
                monkeypatch.setattr(
                    controller, "_mark_job_recording_canceled", slow_cleanup
                )
            else:
                monkeypatch.setattr(
                    controller._audio_capture,
                    "stop",
                    lambda **kwargs: slow_cleanup(**kwargs) or b"",
                )
            controller.cancel_current_action()
        assert transcriber.pushed == [b"\x01" * 8]
    finally:
        release_push.set()
        connect_thread.join(timeout=5)
        controller.shutdown()


@pytest.mark.parametrize("ending", ["quit", "cancel"])
def test_a_retired_finalizer_cannot_start_a_provider_stop_after_join(
    monkeypatch, ending
):
    controller, app, _, _, transcriber, release_connect = (
        _streaming_controller_with_a_blocked_handshake(monkeypatch)
    )
    waiting = threading.Event()
    await_connect = controller._await_stream_connect

    def observed_await(job):
        waiting.set()
        return await_connect(job)

    monkeypatch.setattr(controller, "_await_stream_connect", observed_await)
    try:
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert waiting.wait(timeout=5)
        if ending == "quit":
            controller.shutdown()
        else:
            controller.cancel_current_action()
        release_connect.set()
        job.future.result(timeout=5)

        assert not transcriber.stopped
        assert transcriber.aborted
        assert not transcriber.pushed
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


def test_a_failed_post_stop_flush_saves_its_partial_and_full_audio(
    monkeypatch, tmp_path
):
    controller, app, overlay, recordings, transcriber, release_connect = (
        _streaming_controller_with_a_blocked_handshake(monkeypatch)
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    controller._history_store = history
    recordings_dir = tmp_path / "recordings"
    controller._settings = replace(
        controller._settings, recordings_dir=str(recordings_dir)
    )
    full_wav = pcm16_wav_bytes(b"\x01\x00" * 640, 16_000)
    controller._audio_capture._wav_bytes = full_wav
    partial = "Text received during the buffered audio flush"

    def push_then_fail(_chunk, *, block_timeout_s=None):
        transcriber.on_partial(partial)
        controller.transcription_partial.emit(object(), "Text from an obsolete stream")
        raise TranscriptionError("The service refused the buffered audio.")

    monkeypatch.setattr(transcriber, "push_audio_chunk", push_then_fail)
    connect_thread = controller._stream_connect_thread
    try:
        monkeypatch.setattr("stt_app.controller.STREAMING_LIVE_INSERT_ENABLED", False)
        controller._on_transcription_partial("Older partial text")
        controller.stop_recording()
        release_connect.set()
        assert _pump_until(app, lambda: not controller._jobs)

        assert overlay.state == "Error"
        assert overlay.detail.startswith(
            "Streaming chunk push failed: The service refused the buffered audio."
        )
        entries = history.load()
        assert [entry.text for entry in entries] == [partial]
        kept_audio = Path(entries[0].source_audio_path)
        assert kept_audio.parent == recordings_dir
        assert kept_audio.read_bytes() == recordings.saved[-1][0] == full_wav
        assert controller._text_inserter.calls == []
    finally:
        release_connect.set()
        connect_thread.join(timeout=3)
        controller.shutdown()


def test_a_handshake_the_finalize_outlives_ends_in_a_reported_failure(monkeypatch):
    """The same bound, hit by a handshake that never returned.

    Here `stop_stream()` on the not-yet-published session used to raise
    "Streaming session is not active", which named nothing the user could
    act on; and a stop that does not retire the handshake left it to publish
    the session afterwards. The finalize now aborts it -- which is what
    unblocks a provider parked in its connect wait -- and reports the bound.
    """
    monkeypatch.setattr("stt_app.controller.STREAMING_CONNECT_JOIN_TIMEOUT_S", 0.05)
    (
        controller,
        app,
        overlay,
        recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(monkeypatch)
    delivered: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: delivered.append((token, text))
    )
    try:
        connect_thread = controller._stream_connect_thread
        controller.stop_recording()

        assert _pump_until(app, lambda: not controller._jobs), (
            "the finalize never finished"
        )
        _pump_until(app, lambda: False, timeout=0.3)

        errors = [detail for state, detail in overlay.states if state == "Error"]
        assert len(errors) == 1, errors
        assert errors[0].startswith("The speech service was still connecting"), errors[
            0
        ]
        assert "not active" not in errors[0]
        assert delivered == []
        assert transcriber.aborted is True
        assert recordings.saved and recordings.completed == 0
        assert controller._streaming_recording is False
        assert controller._active_request_token is None

        release_connect.set()  # the handshake returns into a retired session
        connect_thread.join(timeout=5)
        assert not connect_thread.is_alive()
        assert transcriber.pushed == [], "a retired handshake flushed its buffer"
        assert overlay.state == "Error", overlay.states[-1]
    finally:
        release_connect.set()
        controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "cancel",
    [
        pytest.param(
            lambda controller, token: controller.cancel_current_action(),
            id="the cancel hotkey",
        ),
        pytest.param(
            lambda controller, token: controller.cancel_queued_transcription(token),
            id="the queue row's X",
        ),
    ],
)
@pytest.mark.parametrize(
    "handshake_fails_first",
    [False, True],
    ids=["the cancel lands first", "the handshake fails first"],
)
def test_a_cancel_during_the_pending_finalize_keeps_the_handshakes_failure(
    monkeypatch, cancel, handshake_fails_first
):
    """A cancel while the finalize waits for the handshake erased its cause.

    The finalize worker joins the connect thread and then reads the failure
    that thread recorded. A cancel landing while it waits -- the hotkey, or
    the queue row's X -- ran `_reset_streaming_state`, which bumped the
    generation the record was gated on and cleared the record itself: a
    failure arriving after the cancel was refused, one recorded before it
    was wiped, and either way the worker found nothing, called
    `stop_stream()` on a session that was never published and reported
    "Streaming session is not active" for a handshake that had failed on
    an invalid key (the wave-12 concurrency lens). The record belongs to
    the handshake, keyed by its generation, and only the finalize that
    joined it consumes it.
    """
    (
        controller,
        app,
        overlay,
        recordings,
        transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(
        monkeypatch, connect_error=TranscriptionError("Invalid API key.")
    )
    background: list[str] = []
    controller.background_transcription_failed.connect(background.append)
    failed: list[tuple[int, str]] = []
    controller.transcription_failed.connect(
        lambda token, text: failed.append((token, text))
    )
    joining = threading.Event()
    joined = threading.Event()
    proceed = threading.Event()
    original_await = controller._await_stream_connect

    def _await_then_hold(job):
        # Behaviour unchanged; the two events only place the cancel before
        # or after the join returns, so no sleep decides the interleaving.
        joining.set()
        result = original_await(job)
        joined.set()
        assert proceed.wait(timeout=10), "the finalize was never released"
        return result

    monkeypatch.setattr(controller, "_await_stream_connect", _await_then_hold)
    try:
        controller.stop_recording()
        # A cancel before the worker starts skips the handshake entirely.
        assert joining.wait(timeout=3), "the finalize did not start its join"
        token = controller._active_request_token
        assert token is not None
        if handshake_fails_first:
            release_connect.set()
            assert joined.wait(timeout=10), "the finalize never joined"
        cancel(controller, token)
        assert (overlay.state, overlay.detail) == ("Done", "Transcription canceled.")
        assert controller._streaming_recording is False
        if not handshake_fails_first:
            release_connect.set()
            assert joined.wait(timeout=10), "the finalize never joined"
        proceed.set()
        assert _pump_until(app, lambda: not controller._jobs), (
            "the finalize never finished"
        )
        _pump_until(app, lambda: False, timeout=0.3)

        assert failed == [(token, "Invalid API key.")], failed
        assert len(background) == 1, background
        # The finalize registers its session's audio (wave 15), so the
        # canceled job's failure keeps it for Retry and says so.
        assert background[0].endswith(
            " failed: Invalid API key. The audio was kept — use Retry to try again."
        ), background
        assert transcriber.aborted, "the never-published session was left alone"
        assert not transcriber.stopped, "stop_stream() on a session never published"
        # The store agrees on both roads: the X marked nothing, and a job
        # that is background from the cancel on marks nothing when it fails.
        assert recordings.canceled == ["Transcription canceled by user."], (
            recordings.canceled,
            recordings.failed,
        )
    finally:
        proceed.set()
        release_connect.set()
        controller.shutdown()
    _ = app


def test_a_new_dictation_leaves_a_parked_finalizes_handshake_failure_alone(
    monkeypatch,
):
    """The record survives the next session's own handshake and its failure.

    After the cancel the user can dictate again while the first finalize is
    still parked on its join; the next handshake begins before that worker
    has read its record, and may fail as well. One record for all handshakes
    would then hold the newer failure alone, and a begin that cleared every
    record would leave the first worker nothing -- both roads end in
    "Streaming session is not active" for the first dictation, whose
    handshake had failed on the key.
    """
    (
        controller,
        app,
        overlay,
        _recordings,
        _transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(
        monkeypatch, connect_error=TranscriptionError("Invalid API key.")
    )
    failed: list[tuple[int, str]] = []
    controller.transcription_failed.connect(
        lambda token, text: failed.append((token, text))
    )
    joining = threading.Event()
    joined = threading.Event()
    proceed = threading.Event()
    original_await = controller._await_stream_connect

    def _await_then_hold(job):
        joining.set()
        result = original_await(job)
        joined.set()
        assert proceed.wait(timeout=10), "the finalize was never released"
        return result

    monkeypatch.setattr(controller, "_await_stream_connect", _await_then_hold)
    try:
        controller.stop_recording()
        # A cancel before the worker starts skips the handshake entirely.
        assert joining.wait(timeout=3), "the finalize did not start its join"
        first_token = controller._active_request_token
        controller.cancel_current_action()
        release_connect.set()
        assert joined.wait(timeout=10), "the finalize never joined"
        # The first finalize holds its handshake's failure unread. The next
        # dictation's handshake is released already, so it fails at once and
        # records a failure of its own.
        controller.start_recording()
        assert _pump_until(
            app,
            lambda: overlay.state == "Error" and "Invalid API key." in overlay.detail,
        ), overlay.states
        proceed.set()
        assert _pump_until(app, lambda: not controller._jobs), (
            "the first finalize never finished"
        )
        _pump_until(app, lambda: False, timeout=0.3)

        assert failed == [(first_token, "Invalid API key.")], failed
    finally:
        proceed.set()
        release_connect.set()
        controller.shutdown()
    _ = app


def test_a_late_connected_signal_after_a_stop_does_not_repaint_the_overlay(monkeypatch):
    """ "Finalizing streaming transcript..." must survive the handshake landing.

    Once the generation is no longer retired at stop, the connect thread's
    completion signal passes `_on_stream_connect_finished`'s generation check,
    and `_streaming_recording` is still True until the result is delivered --
    so its success arm would paint "Listening / Streaming active. Speak now,
    press hotkey to finalize." over the finalizing message, inviting the user
    to speak into a dictation they had just ended. `_stream_finalize_pending`
    is what stops it.
    """
    release_stop = threading.Event()
    (
        controller,
        app,
        overlay,
        _recordings,
        _transcriber,
        release_connect,
    ) = _streaming_controller_with_a_blocked_handshake(
        monkeypatch, release_stop=release_stop
    )
    connect_signals: list[tuple[int, bool, str]] = []
    # Connected after the controller's own slot, and Qt runs slots in
    # connection order, so the controller has already handled the signal by
    # the time this one fires -- no sleep-and-hope.
    controller.stream_connect_finished.connect(
        lambda generation, ok, text: connect_signals.append((generation, ok, text))
    )
    delivered: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: delivered.append((token, text))
    )
    try:
        controller.stop_recording()
        assert (overlay.state, overlay.detail) == (
            "Processing",
            "Finalizing streaming transcript...",
        )
        release_connect.set()

        assert _pump_until(app, lambda: bool(connect_signals)), (
            "the handshake never reported back"
        )
        assert connect_signals[0][1] is True, "the handshake itself failed"
        assert (overlay.state, overlay.detail) == (
            "Processing",
            "Finalizing streaming transcript...",
        )
    finally:
        release_stop.set()
        release_connect.set()
        _pump_until(app, lambda: bool(delivered), timeout=10.0)
        controller.shutdown()
    _ = app


def test_the_next_dictation_still_reports_its_handshake_as_connected(monkeypatch):
    """The finalize flag is per session, so it has to be cleared with one.

    `_stream_finalize_pending` mutes `_on_stream_connect_finished`'s
    "Streaming active. Speak now, press hotkey to finalize." while a finalize
    is in flight. `_reset_streaming_state` clears it on every path that ends a
    session; without that clear the *next* dictation's handshake landed with
    the flag still set, so the overlay kept reading "Connecting to the speech
    service. You can speak now." -- the line `_start_streaming_recording`
    paints while the socket is still opening -- on a stream that was long
    since connected and recording.

    Both handshakes have to be held open for that to be observable: a
    handshake that has already finished when `_start_streaming_recording`
    reaches its last statement makes that statement paint the connected line
    itself, and the slot's contribution becomes invisible.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
    )
    # One gate per handshake. The controller caches the transcriber across
    # both sessions, so the gates are counted here rather than held per
    # transcriber object.
    gates = [threading.Event(), threading.Event()]
    entered = [threading.Event(), threading.Event()]
    handshakes = []

    class _TwoSessionRecorder(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            index = min(len(handshakes), len(gates) - 1)
            handshakes.append(index)
            entered[index].set()
            assert gates[index].wait(timeout=30), "a handshake was never released"
            self.started = True

        def push_audio_chunk(self, chunk, *, block_timeout_s=None):
            pass

        def stop_stream(self):
            self.stopped = True
            return "first dictation"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _TwoSessionRecorder(),
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        last_recording_store=recordings,
    )
    connect_signals: list[tuple[int, bool, str]] = []
    controller.stream_connect_finished.connect(
        lambda generation, ok, text: connect_signals.append((generation, ok, text))
    )
    delivered: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: delivered.append((token, text))
    )
    try:
        controller.start_recording()
        assert entered[0].wait(timeout=10), "the first handshake never started"
        controller.stop_recording()
        gates[0].set()
        assert _pump_until(app, lambda: bool(delivered)), "the first dictation hung"

        controller.start_recording()
        assert entered[1].wait(timeout=10), "the second handshake never started"
        assert (overlay.state, overlay.detail) == (
            "Listening",
            "Connecting to the speech service. You can speak now.",
        )
        gates[1].set()
        assert _pump_until(app, lambda: len(connect_signals) >= 2), (
            "the second handshake never reported back"
        )
        assert connect_signals[1][1] is True, "the second handshake failed"
        assert (overlay.state, overlay.detail) == (
            "Listening",
            "Streaming active. Speak now, press hotkey to finalize.",
        )
    finally:
        for gate in gates:
            gate.set()
        controller.shutdown()
    _ = app


def test_a_remote_stream_finalize_does_not_queue_behind_a_local_batch_job():
    """Stopping a remote dictation must not wait for unrelated model work.

    `_executor` has one worker so two local models never load at once. A remote
    finalize loads nothing -- it closes a socket -- so sharing that queue only
    meant the transcript appeared minutes late when a local batch job happened
    to be running.
    """
    controller, app = _make_controller()
    try:
        local = AppSettings(engine=DEFAULT_ENGINE)
        remote = AppSettings(engine="deepgram")

        assert controller._stream_finalize_executor_for(local) is controller._executor
        assert (
            controller._stream_finalize_executor_for(remote)
            is controller._stream_finalize_executor
        )
        assert controller._stream_finalize_executor is not controller._executor

        # Testing the selector alone proves nothing: the whole fix can be
        # undone by changing the submit site back to `self._executor`, and
        # a selector-only assertion stays green. Exercise the real submit.
        used = []

        class _RecordingExecutor:
            def __init__(self, label):
                self.label = label

            def submit(self, *args, **kwargs):
                used.append(self.label)
                return concurrent.futures.Future()

            def shutdown(self, *args, **kwargs):
                pass

        controller._executor = _RecordingExecutor("shared")
        controller._stream_finalize_executor = _RecordingExecutor("finalize")
        controller._active_stream_settings = remote
        controller._active_stream_transcriber = FakeStreamingTranscriber()
        controller._submit_stream_finalize()
        assert used == ["finalize"], (
            "a remote finalize was submitted to the shared model worker"
        )

        used.clear()
        controller._active_stream_settings = local
        controller._active_stream_transcriber = FakeStreamingTranscriber()
        controller._submit_stream_finalize()
        assert used == ["shared"], (
            "local streaming must keep finalizing on the shared worker"
        )
    finally:
        controller.shutdown()
    _ = app


def test_a_remote_finalize_waits_behind_an_older_job_it_would_overtake():
    """The fast lane must not paste a later dictation before an earlier one.

    Everything else runs on the single shared worker, so results are delivered
    in recording order. A remote finalize on its own worker can finish while an
    older local job is still transcribing -- reachable by switching the engine
    between two dictations -- and would then be pasted first.
    """
    controller, app = _make_controller()
    try:
        used = []

        class _RecordingExecutor:
            def __init__(self, label):
                self.label = label

            def submit(self, *args, **kwargs):
                used.append(self.label)
                return concurrent.futures.Future()

            def shutdown(self, *args, **kwargs):
                pass

        controller._executor = _RecordingExecutor("shared")
        controller._stream_finalize_executor = _RecordingExecutor("finalize")

        # An older recording is still being transcribed.
        older_token = controller._next_request_token()
        older = controller._register_transcription_job(
            older_token,
            AppSettings(engine=DEFAULT_ENGINE),
            "batch",
        )
        older.future = concurrent.futures.Future()

        controller._active_stream_settings = AppSettings(engine="deepgram")
        controller._active_stream_transcriber = FakeStreamingTranscriber()
        controller._submit_stream_finalize()
        assert used == ["shared"], (
            "a remote finalize overtook an older, still running transcription"
        )

        # Once every older job has produced its result the fast lane is safe
        # again: a foreground delivery flushes older results before its own
        # paste. That includes the finalize job just submitted above, which is
        # itself an older job for the next one.
        for pending in list(controller._jobs.values()):
            if pending.future is not None and not pending.future.done():
                pending.future.set_result("older text")
        used.clear()
        controller._active_stream_settings = AppSettings(engine="deepgram")
        controller._active_stream_transcriber = FakeStreamingTranscriber()
        controller._submit_stream_finalize()
        assert used == ["finalize"]
    finally:
        controller.shutdown()
    _ = app


def test_shutdown_stops_the_stream_finalize_worker():
    """A forgotten executor keeps a non-daemon thread alive past quit."""
    controller, app = _make_controller()
    controller.shutdown()
    assert controller._stream_finalize_executor._shutdown is True
    _ = app


def test_a_failed_reclaim_keeps_the_working_fallback_hotkey():
    """A reclaim attempt must never cost the user the hotkey they already have.

    `HotkeyManager.register` unregisters the current binding before trying the
    new one and does not restore it on failure, so a reclaim tick that fails
    used to leave no hotkey registered at all -- while the idle line kept
    advertising the fallback that no longer existed.
    """
    from stt_app.config import FALLBACK_HOTKEYS
    from stt_app.hotkey import HotkeyRegistrationError

    registered: list[str] = []

    class _PreferredStaysBusy:
        hotkey_id = 1

        def __init__(self):
            self.is_registered = False

        def register(self, hotkey):
            # Mirror the real manager: drop the current binding first.
            self.is_registered = False
            if registered:
                registered.pop()
            if hotkey == "Ctrl+Alt+Space":
                raise HotkeyRegistrationError("in use by another program")
            registered.append(hotkey)
            self.is_registered = True

        def unregister(self):
            self.is_registered = False
            if registered:
                registered.pop()

    manager = _PreferredStaysBusy()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey="Ctrl+Alt+Space")),
        hotkey_manager=manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
    )
    try:
        assert controller._register_hotkey_with_fallback() is True
        assert registered == [FALLBACK_HOTKEYS[0]], registered
        assert controller._active_hotkey == FALLBACK_HOTKEYS[0]

        controller._reclaim_preferred_hotkey()

        assert registered == [FALLBACK_HOTKEYS[0]], (
            "the failed reclaim left the user with no registered hotkey"
        )
        assert manager.is_registered is True
        assert controller._active_hotkey == FALLBACK_HOTKEYS[0]
    finally:
        controller.shutdown()
    _ = app


def test_a_fallback_never_steals_the_users_own_other_hotkeys():
    """The recording fallback runs first, so a collision breaks the rest.

    If the user assigned Ctrl+Alt+F9 to Cancel and the recording hotkey falls
    back onto it, the cancel registration afterwards fails with "in use by
    another program" -- the other program being this app.
    """
    from stt_app.config import FALLBACK_HOTKEYS
    from stt_app.hotkey import HotkeyRegistrationError

    registered: list[str] = []

    class _OnlyPreferredIsBusy:
        hotkey_id = 1
        is_registered = False

        def register(self, hotkey):
            if hotkey == "Ctrl+Alt+Space":
                raise HotkeyRegistrationError("in use by another program")
            registered.append(hotkey)
            self.is_registered = True

        def unregister(self):
            self.is_registered = False

    manager = _OnlyPreferredIsBusy()
    settings = AppSettings(
        hotkey="Ctrl+Alt+Space",
        cancel_hotkey=FALLBACK_HOTKEYS[0],
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
    )
    try:
        registered.clear()
        assert controller._register_hotkey_with_fallback() is True
        assert registered == [FALLBACK_HOTKEYS[1]], (
            f"took {registered}, but {FALLBACK_HOTKEYS[0]} is the user's cancel hotkey"
        )
    finally:
        controller.shutdown()
    _ = app


def test_the_reclaim_recovers_when_a_fallback_frees_up_after_a_total_failure():
    """With nothing registered, retrying only the preferred key never recovers.

    If every key is busy at startup the app has no hotkey at all. The reclaim
    timer used to retry `settings.hotkey` alone, so a fallback becoming free a
    minute later went unnoticed and the user stayed stuck until they opened
    Settings and saved.
    """
    from stt_app.config import FALLBACK_HOTKEYS
    from stt_app.hotkey import HotkeyRegistrationError

    registered: list[str] = []

    class _EverythingBusyAtFirst:
        hotkey_id = 1
        is_registered = False

        def __init__(self):
            self.free = set()

        def register(self, hotkey):
            if hotkey not in self.free:
                raise HotkeyRegistrationError("in use by another program")
            registered.append(hotkey)
            self.is_registered = True

        def unregister(self):
            self.is_registered = False

    manager = _EverythingBusyAtFirst()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey="Ctrl+Alt+Space")),
        hotkey_manager=manager,
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
    )
    try:
        registered.clear()
        assert controller._register_hotkey_with_fallback() is False
        assert controller._active_hotkey == ""
        assert controller._hotkey_reclaim_timer.isActive()

        # A fallback -- not the preferred key -- becomes available.
        manager.free.add(FALLBACK_HOTKEYS[2])
        controller._reclaim_preferred_hotkey()

        assert registered == [FALLBACK_HOTKEYS[2]], (
            "the reclaim only ever retried the preferred hotkey"
        )
        assert controller._active_hotkey == FALLBACK_HOTKEYS[2]
    finally:
        controller.shutdown()
    _ = app


def test_a_vad_auto_stop_is_logged(caplog):
    """A recording that ends by itself must say so in the log.

    Without this a VAD stop is indistinguishable from a hotkey stop, so a user
    reporting "it stopped on its own and transcribed garbage" cannot be
    answered from their log at all -- which is exactly what happened.
    """
    controller, app = _make_controller()
    try:
        capture = FakeCapture()
        controller._audio_capture = capture
        with caplog.at_level(logging.INFO):
            controller.vad_auto_stop_requested.emit(capture)
        assert any(
            "recording_auto_stopped_by_vad" in record.getMessage()
            for record in caplog.records
        ), "a VAD auto-stop left no trace in the log"
    finally:
        controller.shutdown()
    _ = app


def test_switching_windows_during_a_stream_suspends_insertion_instead_of_aborting(
    monkeypatch,
):
    """Tabbing away mid-dictation must not end the session.

    Live insertion writes at the caret, so once another window is in front the
    words would land in the wrong document -- but ending the whole dictation
    for that was far more disruptive than the problem: people switch windows
    mid-thought, and the rest of what they said was simply gone. The recording
    now continues with insertion suspended.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    focus_helper = FakeWindowFocusHelper()

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        window_focus_helper=focus_helper,
    )
    try:
        controller.start_recording()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not controller._streaming_recording:
            app.processEvents()
            time.sleep(0.01)
        assert controller._streaming_recording is True

        focus_helper.current = 987654  # the user switches to another window
        controller._on_stream_focus_poll()

        assert controller._streaming_recording is True, "the dictation was ended"
        assert transcriber.aborted is False
        assert controller._audio_capture is not None, "the microphone was closed"
        assert controller._stream_insertion_suspended is True

        # And it resumes on its own when the target comes back to the front.
        focus_helper.current = focus_helper.captured
        controller._on_stream_focus_poll()
        assert controller._stream_insertion_suspended is False
    finally:
        controller.shutdown()
    _ = app


def test_a_suspended_stream_does_not_paste_into_the_other_window(monkeypatch):
    """Suspended means suspended: no partial may reach the inserter."""
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    inserter = FakeTextInserter()
    transcriber = FakeStreamingTranscriber()
    focus_helper = FakeWindowFocusHelper()

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        window_focus_helper=focus_helper,
    )
    try:
        controller.start_recording()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not controller._streaming_recording:
            app.processEvents()
            time.sleep(0.01)

        # Enough stable words that the locked prefix actually advances: it
        # only commits words that survived a previous partial minus the
        # stability guard and revision window.
        base = "das ist ein laengerer satz mit vielen stabilen woertern"
        controller._on_transcription_partial(base)
        controller._on_transcription_partial(base + " und noch mehr davon")
        pasted_before = len(inserter.calls)
        assert pasted_before >= 1, "live insertion was not running to begin with"

        focus_helper.current = 987654
        controller._on_stream_focus_poll()
        controller._on_transcription_partial(base + " und noch mehr davon hier")
        controller._on_transcription_partial(base + " und noch mehr davon hier auch")

        assert len(inserter.calls) == pasted_before, (
            f"pasted into the foreign window while suspended: {inserter.calls}"
        )
    finally:
        controller.shutdown()
    _ = app


def test_a_partial_after_a_switch_checks_the_focus_before_it_pastes(monkeypatch):
    """The focus poll ticks every 25 ms; a partial that lands between the
    switch and the next tick used to paste into the other window. The partial
    reads the focus itself now, so only the milliseconds to the keystroke
    (the inserter's own foreground check) remain."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _s, **kw: FakeStreamingTranscriber(),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=FakeOverlay(),
        text_inserter=inserter,
        window_focus_helper=focus_helper,
    )
    try:
        controller.start_recording()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not controller._streaming_recording:
            app.processEvents()
            time.sleep(0.01)
        base = "das ist ein laengerer satz mit vielen stabilen woertern"
        controller._on_transcription_partial(base)
        controller._on_transcription_partial(base + " und noch mehr davon")
        pasted_before = len(inserter.calls)
        assert pasted_before >= 1, "live insertion was not running to begin with"

        # The switch happens and no poll tick has run yet.
        focus_helper.current = 987654
        controller._on_transcription_partial(base + " und noch mehr davon hier")
        controller._on_transcription_partial(base + " und noch mehr davon hier auch")

        assert len(inserter.calls) == pasted_before, (
            f"pasted into the foreign window before the poll noticed: {inserter.calls}"
        )
        assert controller._stream_insertion_suspended is True
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "spelling",
    [
        "Ctrl+Win+F9",
        "Win+Ctrl+F9",
        "Control+Win+F9",
        "Ctrl + Win + F9",
        "ctrl+win+f9",
        "  Ctrl+Win+F9  ",
    ],
)
def test_the_fallback_guard_recognises_every_spelling_of_the_same_hotkey(spelling):
    """Windows sees one hotkey; a text comparison sees six different strings.

    The guard exists so a fallback never steals the key the user assigned to
    Cancel. Comparing the typed string let a hand-edited settings.json walk
    straight past it and reintroduce the collision.
    """
    from stt_app.config import FALLBACK_HOTKEYS
    from stt_app.hotkey import HotkeyRegistrationError

    registered: list[str] = []

    class _OnlyPreferredIsBusy:
        hotkey_id = 1
        is_registered = False

        def register(self, hotkey):
            if hotkey == "Ctrl+Alt+Space":
                raise HotkeyRegistrationError("in use by another program")
            registered.append(hotkey)
            self.is_registered = True

        def unregister(self):
            self.is_registered = False

    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey="Ctrl+Alt+Space", cancel_hotkey=spelling)
        ),
        hotkey_manager=_OnlyPreferredIsBusy(),
        cancel_hotkey_manager=FakeHotkeyManager(),
        overlay=FakeOverlay(),
    )
    try:
        registered.clear()
        assert controller._register_hotkey_with_fallback() is True
        assert registered == [FALLBACK_HOTKEYS[1]], (
            f"cancel is bound to {spelling!r}, but the recording fallback took "
            f"{registered} anyway"
        )
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("archive_enabled", [True, False])
def test_a_cancelled_recording_follows_the_archive_setting(
    monkeypatch, tmp_path, archive_enabled
):
    """Cancelling with the hotkey must not be a special case for the audio.

    Answers a direct user question: a separate "keep audio even when
    cancelled" option is not needed, because "Archive every recording to
    folder" already covers the cancel path, and the last-recording slot keeps
    it for Retry either way. Neither can help if the app crashes mid-recording
    -- the WAV only exists in memory until capture.stop() returns.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        save_all_recordings=archive_enabled,
        recordings_dir=str(tmp_path / "recordings"),
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    FakeCapture.instances = []
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=FakeOverlay(),
    )
    try:
        controller.start_recording()
        assert controller._audio_capture is not None
        controller.cancel_current_action()

        capture = FakeCapture.instances[-1]
        archived_path = getattr(capture, "last_saved_path", None)
        if archive_enabled:
            assert archived_path is not None, "the cancelled recording was not archived"
            assert str(tmp_path / "recordings") in str(archived_path)
        else:
            assert archived_path is None, (
                f"archiving is off, yet {archived_path} was written"
            )
    finally:
        controller.shutdown()
    _ = app


def test_the_focus_poll_timer_is_actually_armed_when_a_stream_starts(monkeypatch):
    """Wiring guard for the whole focus feature.

    Both suspension tests call `_on_stream_focus_poll()` directly, so neither
    notices whether anything ever calls it. Guarding the timer's start on
    STREAMING_ABORT_ON_FOCUS_CHANGE once made the suspension dead code *and*
    removed the abort it replaced, so live partials pasted into whatever window
    was in front -- and the suite stayed green.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        # A faster-whisper size explicitly: the default local model is
        # the batch-only Parakeet, which the controller refuses to stream.
        model_size="small",
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _s, **kw: FakeStreamingTranscriber(),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings), overlay=FakeOverlay()
    )
    try:
        assert controller._focus_poll_timer.isActive() is False
        controller.start_recording()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not controller._streaming_recording:
            app.processEvents()
            time.sleep(0.01)

        assert controller._focus_poll_timer.isActive() is True, (
            "nothing polls the focus, so a window switch is never noticed"
        )
        controller.stop_recording()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and controller._focus_poll_timer.isActive():
            app.processEvents()
            time.sleep(0.01)
        assert controller._focus_poll_timer.isActive() is False, (
            "the focus poll kept running after the recording stopped"
        )
    finally:
        controller.shutdown()
    _ = app


def test_a_post_paste_background_failure_offers_no_action_at_all(monkeypatch):
    """Wiring guard: Retry here re-transcribes a *different* recording.

    `error_action=None` does not mean "no action" -- the overlay treats
    anything that is not Insert as Retry. Retry re-runs the last FAILED
    recording, which is cleared only on the foreground path, so it can paste an
    older recording on top of text that is already in the document.
    """
    from stt_app.config import OVERLAY_ERROR_ACTION_INSERT, OVERLAY_ERROR_ACTION_NONE

    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    try:
        job = controller._register_transcription_job(
            controller._next_request_token(),
            AppSettings(hotkey=FALLBACK_HOTKEY),
            "batch",
        )

        controller._last_insert_may_have_pasted = True
        controller._report_background_insertion_failure(job, "der transkript")
        state, detail = overlay.states[-1][0], overlay.states[-1][1]
        action = overlay.state_kwargs[-1].get("error_action")
        assert state == "Error"
        assert action == OVERLAY_ERROR_ACTION_NONE, (
            f"offered {action!r}; Retry would re-transcribe another recording"
        )
        assert "was was" not in detail, f"duplicated verb in: {detail!r}"
        assert "inserted, but the clipboard" in detail

        controller._last_insert_may_have_pasted = False
        controller._report_background_insertion_failure(job, "der transkript")
        assert overlay.state_kwargs[-1].get("error_action") == (
            OVERLAY_ERROR_ACTION_INSERT
        )
    finally:
        controller.shutdown()
    _ = app


def test_a_foreground_post_paste_failure_also_offers_no_action(monkeypatch):
    """The twin of the background case, missed when that one was fixed.

    Reachable through "Insert transcript again": a post-paste failure
    there left a Retry button, and Retry re-transcribes the last FAILED
    recording -- cleared only on the foreground ready path, so it can be an
    entirely different recording pasted on top of what was just inserted.
    """
    from stt_app.config import OVERLAY_ERROR_ACTION_NONE
    from stt_app.text_inserter import TextMayHaveBeenPastedError

    overlay = FakeOverlay()

    class _PastedThenFailed:
        def insert_text_with_options(self, *args, **kwargs):
            raise TextMayHaveBeenPastedError(
                "Text pasted but clipboard restore failed: busy"
            )

        def insert_text(self, *args, **kwargs):
            raise TextMayHaveBeenPastedError("Text pasted but restore failed")

    controller, app = _make_controller(
        overlay=overlay, text_inserter=_PastedThenFailed()
    )
    try:
        assert not controller._insert_text_at_target(
            "hallo welt", restore_focus=False, target_handle=987
        )
        assert overlay.states[-1][0] == "Error"
        assert overlay.state_kwargs[-1].get("error_action") == (
            OVERLAY_ERROR_ACTION_NONE
        ), "a Retry button here re-transcribes a different recording"
    finally:
        controller.shutdown()
    _ = app


def test_a_slow_handshake_is_still_aborted_when_the_microphone_fails(monkeypatch):
    """The abort must survive the case it exists for.

    With an instant fake transcriber the abort runs synchronously and every
    test passes. Only a handshake that is still in flight takes the detached
    path -- and there a generation check could never match, because the caller
    bumps the same counter one statement later. The abort was therefore skipped
    every time it actually mattered, the provider socket stayed published, and
    every later dictation failed with "Streaming session already active" until
    the app was restarted.
    """
    released = threading.Event()

    class _SlowToConnect(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            released.wait(timeout=5.0)
            return super().start_stream(on_partial=on_partial, on_error=on_error)

    transcriber = _SlowToConnect()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCaptureFails)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda _s, **kw: transcriber
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(
                hotkey=FALLBACK_HOTKEY,
                mode="streaming",
                # A faster-whisper size explicitly: the default local model is
                # the batch-only Parakeet, which the controller refuses to stream.
                model_size="small",
            )
        ),
        overlay=FakeOverlay(),
    )
    try:
        controller.start_recording()
        # The capture failed while the handshake was still running.
        released.set()

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and not transcriber.aborted:
            app.processEvents()
            time.sleep(0.01)

        assert transcriber.started is True, "the handshake never ran"
        assert transcriber.aborted is True, (
            "the provider session was left published; every later dictation "
            "would fail with 'Streaming session already active'"
        )
    finally:
        released.set()
        controller.shutdown()
    _ = app


def test_retry_after_microphone_start_failure_uses_a_separate_provider(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    aborted = threading.Event()

    class _ConnectingProvider(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            if entered.is_set():
                raise TranscriptionError("Streaming session already active.")
            entered.set()
            assert release.wait(timeout=5.0)
            super().start_stream(on_partial=on_partial, on_error=on_error)

        def abort_stream(self):
            super().abort_stream()
            aborted.set()

    class _FailingCapture(FakeCapture):
        def start(self):
            assert entered.wait(timeout=2.0)
            raise AudioCaptureError("no mic")

    first = _ConnectingProvider()
    second = FakeStreamingTranscriber()
    transcribers = iter((first, second))
    captures = iter((_FailingCapture(), FakeCapture()))
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_kw: next(transcribers)
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(engine="deepgram", mode="streaming", hotkey=FALLBACK_HOTKEY)
        )
    )
    monkeypatch.setattr(
        controller, "_build_audio_capture", lambda **_kw: next(captures)
    )
    try:
        controller.start_recording()
        assert controller._overlay.state == "Error"
        assert not first.started

        controller.start_recording()
        assert _pump_until(app, lambda: second.started, timeout=2.0)
        assert controller._active_stream_transcriber is second
        assert controller._overlay.state == "Listening"

        release.set()
        assert aborted.wait(timeout=2.0)
        assert first.started
        assert not second.aborted
        assert _pump_until(
            app, lambda: not controller._transcriber_runtime_lock.locked(), timeout=2.0
        )
    finally:
        release.set()
        controller.shutdown()
        assert _pump_until(app, lambda: not controller._transcription_runtime_active())


def test_a_failed_connect_thread_start_releases_the_shared_runtime(monkeypatch):
    provider = FakeStreamingTranscriber()
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_kw: provider
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(engine="deepgram", mode="streaming", hotkey=FALLBACK_HOTKEY)
        )
    )
    start = threading.Thread.start

    def refuse_connect_thread(thread):
        if thread.name == "stt-stream-connect":
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse_connect_thread)
    try:
        controller.start_recording()
        assert controller._overlay.state == "Error"
        assert controller._stream_connect_thread is None
        assert controller._stream_session_token is None
        assert not provider.started
        assert not controller._transcription_runtime_active()
        assert not controller._transcriber_runtime_lock.locked()
    finally:
        controller.shutdown()
    _ = app


def test_a_stale_abort_does_not_tear_down_a_newer_session():
    """The skip branch, which had no test at all.

    Two guards were already wrong here. A generation counter could never
    match, because the teardown bumps it one statement later. Object identity
    was wrong in both directions: `_active_stream_transcriber` is briefly None
    while the next session starts, and it is a shared cached object either
    way. The token is set only by a new handshake, so it answers exactly the
    question that matters.
    """
    controller, app = _make_controller(overlay=FakeOverlay())
    try:
        # (a) Nothing newer: the orphan must be aborted.
        orphan = FakeStreamingTranscriber()
        controller._stream_connect_token = object()
        controller._stream_connect_thread = None
        controller._teardown_pending_stream_connect(orphan)
        assert orphan.aborted is True, "an orphaned handshake was left published"

        # (b) A newer handshake claims the slot while the abort is still
        # joining. The detached aborter must leave it alone.
        superseded = FakeStreamingTranscriber()
        release = threading.Event()
        joining = threading.Event()

        def _slow_handshake():
            joining.set()
            release.wait(timeout=5.0)

        thread = threading.Thread(target=_slow_handshake, daemon=True)
        controller._stream_connect_token = object()
        controller._stream_connect_thread = thread
        thread.start()
        assert joining.wait(timeout=5.0)

        controller._teardown_pending_stream_connect(superseded)
        aborters = [
            t for t in threading.enumerate() if t.name == "stt-stream-connect-abort"
        ]
        assert aborters, "the teardown did not detach an aborter"
        # A newer handshake starts before the aborter wakes.
        controller._stream_connect_token = object()
        release.set()
        thread.join(timeout=5.0)
        for aborter in aborters:
            aborter.join(timeout=5.0)
            assert not aborter.is_alive()

        assert superseded.aborted is False, (
            "the abort tore down a session that a newer handshake owns"
        )
    finally:
        controller.shutdown()
    _ = app


def test_a_retired_handshakes_failure_does_not_silence_the_live_session(monkeypatch):
    """A cancelled session's failed handshake used to make the next one deaf.

    `_begin_stream_connect`'s `except BaseException` arm sets
    `_stream_chunk_error_reported` so the PortAudio callback stops pushing
    into a transcriber whose `start_stream` just raised -- otherwise the user
    is shown "Streaming chunk push failed: session is not active" instead of
    the real cause, such as an invalid API key. That write had no generation
    check, while the two statements after it (dropping the buffer, and the
    completion signal's handler) both have one. So: session A's handshake is
    slow, the user cancels and starts session B, A's handshake then fails, and
    the flag it sets belongs to B -- which drops every further audio chunk in
    `_on_stream_audio_chunk` and, because only `_start_streaming_recording`
    ever clears the flag, stays deaf for the whole dictation and delivers the
    one chunk it managed as a successful "Done".
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
    )
    gates = [threading.Event(), threading.Event()]
    entered = [threading.Event(), threading.Event()]
    handshakes: list[int] = []
    pushed: list[bytes] = []

    class _FailingThenWorking(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            index = min(len(handshakes), len(gates) - 1)
            handshakes.append(index)
            entered[index].set()
            assert gates[index].wait(timeout=30), "a handshake was never released"
            if index == 0:
                raise TranscriptionError("invalid API key")
            self.started = True

        def push_audio_chunk(self, chunk, *, block_timeout_s=None):
            pushed.append(bytes(chunk))

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FailingThenWorking(),
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        last_recording_store=recordings,
    )
    try:
        controller.start_recording()
        assert entered[0].wait(timeout=10), "the first handshake never started"
        thread_a = controller._stream_connect_thread
        assert thread_a is not None
        controller.cancel_current_action()  # the cancel hotkey, A still connecting

        # B starts and connects while A is still blocked inside start_stream.
        gates[1].set()
        controller.start_recording()
        assert entered[1].wait(timeout=10), "the second handshake never started"
        thread_b = controller._stream_connect_thread
        assert thread_b is not None and thread_b is not thread_a
        thread_b.join(timeout=10)
        controller._on_stream_audio_chunk(b"\x01" * 8)
        assert pushed == [b"\x01" * 8], "the live session was not connected"

        # Only now does A's handshake fail. Joining its thread is what makes
        # the ordering a fact rather than a sleep: the flag write happens
        # before `_connect` returns.
        gates[0].set()
        thread_a.join(timeout=10)
        assert thread_a.is_alive() is False

        assert controller._stream_chunk_error_reported is False, (
            "a retired handshake's failure silenced the live session"
        )
        for index in range(2, 6):
            controller._on_stream_audio_chunk(bytes([index]) * 8)
        assert len(pushed) == 5, f"the live session recorded only {len(pushed)} chunks"
    finally:
        for gate in gates:
            gate.set()
        controller.shutdown()
    _ = app


def test_a_stale_runtime_failure_leaves_a_live_batch_recording_alone(monkeypatch):
    """A cancelled stream's error must not tear down an unrelated recording.

    `_on_stream_runtime_failed` asked only whether *anything* was live --
    `_audio_capture is not None or _active_stream_transcriber is not None or
    _streaming_recording` -- and an ordinary batch recording satisfies the
    first disjunct. A provider that fires `on_error` after its session was
    cancelled therefore stopped the microphone of the recording the user had
    started since and replaced Listening with Error. The real Nemotron worker
    did exactly that for an aborted run.
    """
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: FakeStreamingTranscriber(),
    )
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
        ),
        overlay=overlay,
        last_recording_store=recordings,
    )
    try:
        controller.start_recording()
        retired_token = controller._stream_session_token
        assert retired_token is not None
        controller.cancel_current_action()

        # An ordinary batch recording, started after the cancel.
        controller._settings = replace(controller._settings, mode="batch")
        controller.start_recording()
        capture = controller._audio_capture
        assert capture is not None
        assert overlay.state == "Listening"

        controller._on_stream_runtime_failed(
            retired_token, "Nemotron streaming failed: session was torn down"
        )

        assert controller._audio_capture is capture, (
            "a cancelled stream's error stopped a live batch recording"
        )
        assert capture.stopped is False
        assert overlay.state == "Listening"
    finally:
        controller.shutdown()
    _ = app


def test_an_abandoned_handshakes_error_cannot_reach_a_later_recording(monkeypatch):
    """The arm that builds the capture returns without resetting the session.

    `_start_streaming_recording`'s `except Exception` arm around
    `_build_audio_capture` calls `_teardown_pending_stream_connect` and
    returns -- it never runs `_reset_streaming_state`, so that helper is the
    only place the abandoned session's identity can be retired. Left set, the
    handshake it abandoned still matched when its provider fired `on_error`,
    and the activity test then found the batch recording the user had started
    since and tore it down.
    """

    class _ExplodingCapture:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("the capture could not be constructed")

    captures: list[object] = [_ExplodingCapture]
    monkeypatch.setattr(
        "stt_app.controller.AudioCapture",
        lambda *args, **kwargs: captures[0](*args, **kwargs),
    )
    registered: list[object] = []

    class _CallbackKeeper(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            self.started = True
            registered.append(on_error)

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _CallbackKeeper(),
    )
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
        ),
        overlay=overlay,
        last_recording_store=recordings,
    )
    try:
        controller.start_recording()
        assert overlay.state == "Error", "the capture failure was not reported"
        assert _pump_until(app, lambda: bool(registered)), (
            "the handshake never registered an error callback"
        )
        abandoned_on_error = registered[0]

        # The microphone works again; an ordinary batch recording is started.
        captures[0] = FakeCapture
        controller._settings = replace(controller._settings, mode="batch")
        controller.start_recording()
        capture = controller._audio_capture
        assert capture is not None
        assert overlay.state == "Listening"

        abandoned_on_error("the abandoned socket died")
        _pump_until(app, lambda: controller._audio_capture is None, timeout=1.0)

        assert controller._audio_capture is capture, (
            "an abandoned handshake's error stopped a live batch recording"
        )
        assert overlay.state == "Listening"
    finally:
        controller.shutdown()
    _ = app


def test_the_live_sessions_runtime_failure_still_tears_the_stream_down(monkeypatch):
    """The negative control: an identified, live failure behaves as before."""
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: FakeStreamingTranscriber(),
    )
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
        ),
        overlay=overlay,
        last_recording_store=recordings,
    )
    try:
        controller.start_recording()
        capture = controller._audio_capture
        assert capture is not None

        controller._on_stream_runtime_failed(
            controller._stream_session_token, "the socket died"
        )

        assert controller._audio_capture is None
        assert capture.stopped is True
        assert controller._streaming_recording is False
        assert overlay.state == "Error"
        assert "the socket died" in overlay.detail
    finally:
        controller.shutdown()
    _ = app


def test_a_providers_error_callback_carries_the_session_it_was_registered_for(
    monkeypatch,
):
    """The token has to come from the handshake, not from whatever is live.

    Reading the live token when the callback fires is the same defect one
    level down: a provider whose session was retired would still be answered
    with the current session's identity. `_begin_stream_connect` therefore
    hands each `start_stream` an `on_error` closure carrying that handshake's
    own token.
    """
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    registered: list[object] = []

    class _CallbackKeeper(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            self.started = True
            self.on_partial = on_partial
            self.on_error = on_error
            registered.append(on_error)

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _CallbackKeeper(),
    )
    overlay = FakeOverlay()
    recordings = FakeLastRecordingStore()
    recordings.load = lambda: None
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
        ),
        overlay=overlay,
        last_recording_store=recordings,
    )
    emitted: list[tuple[object, str]] = []
    controller.stream_runtime_failed.connect(
        lambda token, text: emitted.append((token, text))
    )
    try:
        controller.start_recording()
        _pump_until(app, lambda: bool(registered))
        assert registered, "start_stream was never given an error callback"
        session_a_on_error = registered[0]
        token_a = controller._stream_session_token

        controller.cancel_current_action()
        controller.start_recording()
        _pump_until(app, lambda: len(registered) >= 2)
        token_b = controller._stream_session_token
        assert token_b is not token_a, "the second handshake reused the token"

        # A's provider fires late, after B owns the controller.
        session_a_on_error("A died")
        _pump_until(app, lambda: bool(emitted))

        assert emitted == [(token_a, "A died")], (
            "the late callback was attributed to the live session"
        )
    finally:
        controller.shutdown()
    _ = app


def test_an_empty_streaming_result_keeps_the_previous_transcript():
    """A dictation that produced nothing must not erase the one before it.

    `_last_transcript` is what the tray's "Insert transcript again" and
    the overlay's Copy act on. Assigning it before the empty check meant an
    empty streaming session reported "No transcript available" while the
    earlier dictation was still in history. The batch silence-gate path
    already got this right.
    """
    controller, app = _make_controller(overlay=FakeOverlay())
    try:
        controller._last_transcript = "die vorherige diktierte nachricht"
        controller._active_session_mode = "streaming"
        controller._streaming_recording = True

        controller._on_transcription_ready("")

        assert controller._last_transcript == "die vorherige diktierte nachricht", (
            "an empty streaming result erased the previous transcript"
        )
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("failure", [RuntimeError, _NotAnException])
def test_a_raising_cancel_hook_clear_still_releases_the_runtime(
    monkeypatch, caplog, failure
):
    """The clear runs in the preload's `finally`, right before `release()`.

    Unguarded, a setter that raises there skips the release and strands
    `_transcriber_runtime_lock` for the process lifetime: every later preload
    and audio import blocks forever, and every dictation quietly builds its
    own isolated multi-gigabyte runtime instead.

    Both classes, because the guard was `except Exception` and the release was
    a sibling statement rather than a `finally`: a `BaseException` from the
    setter walked straight past both. The preload's own body already has an
    `except BaseException` arm for exactly this reason; the `finally` below it
    re-opened the hole.
    """
    controller, app, _overlay, settings = _preloading_controller(monkeypatch)
    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    released: list[bool] = []
    calls: list[object] = []

    class HostileTranscriber:
        def set_cancel_check(self, cancel_check):
            calls.append(cancel_check)
            if cancel_check is None:
                raise failure("a setter that raises on the clear")

        def preload_model(self):
            return None

    class Lease:
        transcriber = HostileTranscriber()

        def release(self):
            released.append(True)

    monkeypatch.setattr(
        controller, "_download_model_for_preload", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        controller, "_acquire_transcriber_runtime", lambda *_a, **_k: Lease()
    )

    with caplog.at_level(logging.ERROR):
        controller._preload_model_worker(settings, generation, key)

    assert calls[-1] is None, "the clear was never attempted"
    assert released == [True], "the runtime lease was stranded"
    assert any("cancel hook" in record.getMessage() for record in caplog.records), (
        "the failed clear was swallowed without a log line"
    )
    controller.shutdown()
    _ = app


def test_a_failed_microphone_open_does_not_strand_the_runtime_lock(monkeypatch):
    """The capture is built after the lease block and before it is stored.

    The caller owns the lease in that window. No statement in
    `_build_audio_capture` is known to raise today -- the stored threshold is
    already coerced and clamped by `AppSettings.from_dict` -- so this guards
    depth rather than a live trigger, and it is worth it because a leak strands
    `_transcriber_runtime_lock` for the process lifetime: every later preload
    and audio import blocks forever, every dictation quietly builds its own
    isolated runtime, and `_transcription_runtime_active()` stays True so no
    deferred cache reset ever runs.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
    )
    overlay = FakeOverlay()
    release_connect = threading.Event()
    entered = threading.Event()
    transcriber = _HandshakeRecorder(release_connect, entered)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    def _explode(*_args, **_kwargs):
        raise ValueError("could not read vad_energy_threshold")

    monkeypatch.setattr(controller, "_build_audio_capture", _explode)

    try:
        controller.start_recording()
        assert entered.wait(timeout=2)
        assert overlay.states[-1][0] == "Error"
        assert controller._transcription_runtime_active()
    finally:
        release_connect.set()
    # The worker owns the lease until its handshake has really returned.
    assert _pump_until(
        app, lambda: not controller._transcription_runtime_active(), timeout=2
    ), "the runtime is still marked in use after a failed start"
    assert transcriber.aborted
    # The decisive one: a later shared acquisition must not block.
    acquired = controller._transcriber_runtime_lock.acquire(timeout=2.0)
    try:
        assert acquired is True, "the runtime lock was stranded"
    finally:
        if acquired:
            controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


def test_a_base_exception_in_the_worker_still_resolves_the_job(monkeypatch):
    """The terminal signal is emitted after the `try`, not inside it.

    Anything escaping that block leaves the overlay in Processing with no
    error and no Retry, and the job never resolves -- for the rest of the
    session. A cancel check or progress callback raising a `BaseException`
    is the reachable supplier.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)

    class HostileTranscriber:
        runtime_device = "cpu"

        def set_cancel_check(self, _cancel_check):
            return None

        def set_progress_callback(self, _callback):
            return None

        def transcribe_batch(self, _audio):
            raise BaseException("a callback that raises outside Exception")

        def close(self):
            return None

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: HostileTranscriber(),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    failures: list[tuple[int, str]] = []
    controller.transcription_failed.connect(
        lambda token, message: failures.append((token, message))
    )

    token = controller._active_request_token or 1
    controller._transcribe_worker(token, b"RIFF", settings)
    app.processEvents()

    assert failures, "the job never resolved; the overlay would stay in Processing"
    assert "BaseException" in failures[-1][1]
    controller.shutdown()
    _ = app


def test_a_failed_microphone_open_does_not_orphan_the_provider_session(monkeypatch):
    """Releasing the lease is not the whole cleanup.

    `_begin_stream_connect` has already spawned the handshake, so `start_stream`
    completes and publishes a session nobody owns. Every streaming provider
    refuses a second session, so the *next* dictation fails with "Streaming
    session already active" and its audio is only preserved for Retry -- and a
    remote provider's socket stays open in the meantime.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    def _explode(*_args, **_kwargs):
        raise ValueError("could not open the microphone")

    monkeypatch.setattr(controller, "_build_audio_capture", _explode)

    controller.start_recording()
    app.processEvents()

    assert overlay.states[-1][0] == "Error"
    assert transcriber.started is False or transcriber.aborted is True, (
        "the handshake published a session that nothing owns: started="
        f"{transcriber.started} aborted={transcriber.aborted}"
    )
    controller.shutdown()
    _ = app


def test_a_base_exception_while_acquiring_the_runtime_does_not_strand_the_lock(
    monkeypatch,
):
    """`_acquire_transcriber_runtime` cleans up under `except Exception`.

    Its two arms only undo their own bookkeeping and re-raise, so the narrower
    catch bought nothing and cost everything: a `BaseException` from
    `create_transcriber` skipped `release()` and left
    `_transcriber_runtime_lock` held for the process lifetime. The worker's own
    `finally` cannot help -- the lease is still `None` when the acquire raises.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    def _explode(*_args, **_kwargs):
        raise BaseException("runtime construction died")

    monkeypatch.setattr(controller, "_get_or_create_transcriber", _explode)

    with pytest.raises(BaseException, match="runtime construction died"):
        controller._acquire_transcriber_runtime(settings)

    assert controller._transcription_runtime_active() is False, (
        "the runtime is still marked in use after a failed acquisition"
    )
    acquired = controller._transcriber_runtime_lock.acquire(timeout=2.0)
    try:
        assert acquired is True, "the runtime lock was stranded"
    finally:
        if acquired:
            controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


def test_a_base_exception_from_the_isolated_runtime_does_not_leak_the_use_count(
    monkeypatch,
):
    """The other arm of `_acquire_transcriber_runtime`, which had no test.

    The existing test patches `_get_or_create_transcriber`, which only the
    *shared-lock* arm calls. The isolated arm is the one that actually reaches
    `create_transcriber`, and its guard was never exercised. It holds no lock,
    but the runtime count it increments gates
    `_transcription_runtime_active()`, and while that reads True no deferred
    transcriber-cache reset can ever run.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    def _explode(*_args, **_kwargs):
        raise BaseException("isolated runtime construction died")

    monkeypatch.setattr("stt_app.controller.create_transcriber", _explode)

    # Hold the shared lock so the acquisition is forced down the isolated arm.
    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    try:
        with pytest.raises(BaseException, match="isolated runtime construction died"):
            controller._acquire_transcriber_runtime(settings)
    finally:
        controller._transcriber_runtime_lock.release()

    assert controller._transcription_runtime_active() is False, (
        "the isolated arm left the runtime marked in use"
    )
    controller.shutdown()
    _ = app


def test_a_lease_that_cannot_be_constructed_closes_the_isolated_runtime(monkeypatch):
    """The guard was widened to span the lease constructor; nothing drove it.

    `create_transcriber` raising was already covered -- the pre-widening code
    decremented on that path too, so the existing test passes against it. What
    the widening actually added is coverage for a raise *between* the
    successful construction and the lease, and that arm has a second job the
    shared arm does not: the runtime it just built is isolated, so no cache
    holds it. A Node child process or an ONNX session would stay alive with
    nothing able to close it.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    closed: list[str] = []

    class Runtime:
        def close(self):
            closed.append("closed")

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: Runtime()
    )

    def _explode(*_args, **_kwargs):
        raise BaseException("lease construction died")

    monkeypatch.setattr("stt_app.controller._TranscriberRuntimeLease", _explode)

    # Hold the shared lock so the acquisition is forced down the isolated arm.
    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    try:
        with pytest.raises(BaseException, match="lease construction died"):
            controller._acquire_transcriber_runtime(settings)
    finally:
        controller._transcriber_runtime_lock.release()

    assert closed == ["closed"], (
        "the isolated runtime was orphaned: no lease and no cache reference, "
        "so nothing can ever close it"
    )
    assert controller._transcription_runtime_active() is False, (
        "the isolated arm left the runtime marked in use"
    )
    controller.shutdown()
    _ = app


def test_a_runtime_that_refuses_to_close_still_gives_back_the_use_count(monkeypatch):
    """The close must not be able to skip the decrement.

    `_close_cached_transcriber` swallows `Exception`, so only a `BaseException`
    out of `close()` reaches this -- and while the count stays raised
    `_transcription_runtime_active()` reads True, which blocks every deferred
    transcriber-cache reset for the process lifetime.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    class StubbornRuntime:
        def close(self):
            raise BaseException("close died")

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: StubbornRuntime()
    )

    def _explode(*_args, **_kwargs):
        raise BaseException("lease construction died")

    monkeypatch.setattr("stt_app.controller._TranscriberRuntimeLease", _explode)

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    try:
        with pytest.raises(BaseException):
            controller._acquire_transcriber_runtime(settings)
    finally:
        controller._transcriber_runtime_lock.release()

    assert controller._transcription_runtime_active() is False
    controller.shutdown()
    _ = app


def test_a_base_exception_starting_the_stream_does_not_strand_the_runtime_lock(
    monkeypatch,
):
    """The outermost frame that holds the lease caught only `Exception`.

    Two guards below this one were widened to `BaseException` precisely to
    stop the lease being stranded; this block acquires the very lease they
    protect and `_begin_stream_connect` starts a thread, so `Thread.start`
    raising `RuntimeError`... is an `Exception`. What is not: anything a
    provider callback can raise on the way out. While
    `_transcriber_runtime_lock` is held, every later preload and audio import
    blocks forever and every dictation builds its own isolated runtime.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        model_size="small",
        mode="streaming",
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda *_a, **_k: FakeStreamingTranscriber(),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    def _explode(*_args, **_kwargs):
        raise BaseException("the handshake died")

    monkeypatch.setattr(controller, "_begin_stream_connect", _explode)

    with pytest.raises(BaseException, match="the handshake died"):
        controller._start_streaming_recording()

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True, (
        "the shared runtime lock was stranded for the process lifetime"
    )
    controller._transcriber_runtime_lock.release()
    assert controller._transcription_runtime_active() is False
    controller.shutdown()
    _ = app


def test_a_base_exception_starting_the_stream_tears_down_the_handshake(monkeypatch):
    """Releasing the lease is not enough; the handshake is already running.

    `_begin_stream_connect` has spawned it by the time anything below can
    fail, so `start_stream` completes and publishes a session nobody owns.
    Every streaming provider refuses a second session, so the next dictation
    fails with "Streaming session already active" until the app restarts, and
    a remote provider's socket stays open and billed until then. The two arms
    below the capture guard have done this teardown for that reason; the
    `BaseException` arm was added without it.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        model_size="small",
        mode="streaming",
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda *_a, **_k: FakeStreamingTranscriber(),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    torn_down: list[object] = []

    def _explode(*_args, **_kwargs):
        raise BaseException("the handshake died")

    monkeypatch.setattr(controller, "_begin_stream_connect", _explode)
    monkeypatch.setattr(
        controller,
        "_teardown_pending_stream_connect",
        lambda transcriber, **_kwargs: torn_down.append(transcriber),
    )

    with pytest.raises(BaseException, match="the handshake died"):
        controller._start_streaming_recording()

    assert len(torn_down) == 1, (
        "the handshake was left published on the shared transcriber, so every "
        "later dictation is refused with 'Streaming session already active'"
    )
    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


def test_a_base_exception_before_the_transcriber_exists_reports_the_real_failure(
    monkeypatch,
):
    """The teardown arm is reachable before `transcriber` is bound.

    `_acquire_transcriber_runtime` is inside the same `try`, so a
    `BaseException` from it reaches the arm that tears the handshake down,
    before `transcriber` would otherwise exist.

    What this pins is the behaviour: the real failure reaches the caller and
    the shared lock comes back. It does **not** pin the pre-binding of
    `transcriber` -- measured, removing that line and its `is not None` guard
    together leaves this test green, because the teardown's own
    `except BaseException` catches the `UnboundLocalError` from evaluating the
    argument. The binding is kept for the log, not for the control flow.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        model_size="small",
        mode="streaming",
    )
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    def _explode(*_args, **_kwargs):
        raise BaseException("acquisition died")

    monkeypatch.setattr(controller, "_acquire_transcriber_runtime", _explode)

    with pytest.raises(BaseException, match="acquisition died"):
        controller._start_streaming_recording()

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


def test_a_lease_whose_close_dies_still_hands_the_runtime_back(monkeypatch):
    """The close and the hand-back were two statements with no `finally`.

    `_close_cached_transcriber` swallows `Exception` but not `BaseException`,
    and `release()` marks itself released before either runs, so a close that
    died skipped `_release_transcriber_runtime` permanently and a retry was a
    no-op. That strands `_transcriber_runtime_lock` for the process lifetime:
    every later preload and audio import blocks forever, every dictation
    silently builds its own isolated runtime, and no deferred cache reset runs.

    It is the same hazard as the guard in `_acquire_transcriber_runtime`, one
    frame further out, and it is the shared root of three symptoms: every
    worker calls `release()` from a `finally` that sits *outside* its own
    `except BaseException` arm, so the escaping exception also swallowed the
    terminal signal.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    class StubbornRuntime:
        def close(self):
            raise BaseException("close died")

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    controller._increment_transcriber_runtime_count()
    lease = controller_module._TranscriberRuntimeLease(
        controller,
        StubbornRuntime(),
        owns_shared_lock=True,
        close_on_release=True,
    )

    # It must not raise either: every caller reaches `release()` from a
    # `finally` that sits outside its own `except BaseException` arm and emits
    # its terminal signal afterwards, so a raising release swallowed that
    # signal -- the overlay stuck in Processing with no error and no Retry.
    lease.release()

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True, (
        "the shared runtime lock was stranded for the process lifetime"
    )
    controller._transcriber_runtime_lock.release()
    assert controller._transcription_runtime_active() is False
    controller.shutdown()
    _ = app


def test_a_deferred_reset_that_dies_still_lets_the_worker_report(monkeypatch):
    """Guarding only the lease's own close left the same failure a second door.

    `release()` hands back through `_release_transcriber_runtime`, and that
    applies the deferred cache reset -- which closes the *cached* transcriber
    through the same `_close_cached_transcriber` that swallows `Exception` but
    not `BaseException`. So the exact failure the `try` above it was added to
    survive still escaped, and the caller is a worker that emits its terminal
    signal after this call: overlay stuck in Processing with no error and no
    Retry, or `_streaming_recording` stuck True.

    The lease's own runtime is deliberately fine here and
    `close_on_release=False`, so only the deferred reset can be the cause.

    Two things must survive the swallow: the admission lock, handed back
    inside that method's own `finally` before anything can escape, and the
    pending flag, which a failed reset leaves set so the next release retries.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    class StubbornRuntime:
        def close(self):
            raise BaseException("close died")

    controller._transcriber_cache = StubbornRuntime()
    with controller._transcriber_runtime_state_lock:
        controller._pending_transcriber_cache_reset = True

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    controller._increment_transcriber_runtime_count()
    lease = controller_module._TranscriberRuntimeLease(
        controller,
        object(),
        owns_shared_lock=True,
        close_on_release=False,
    )

    lease.release()

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True, (
        "the shared runtime lock was stranded for the process lifetime"
    )
    controller._transcriber_runtime_lock.release()
    assert controller._transcription_runtime_active() is False
    with controller._transcriber_runtime_state_lock:
        assert controller._pending_transcriber_cache_reset is True, (
            "a reset that failed must stay pending so the next release retries"
        )

    # The stubborn runtime is still cached, and shutdown would close it again.
    controller._transcriber_cache = None
    controller.shutdown()
    _ = app


def test_a_shutdown_during_construction_closes_the_runtime_exactly_once(monkeypatch):
    """Clearing `orphan` after the close let the except arm close it again.

    `_close_cached_transcriber` swallows `Exception` but not `BaseException`,
    so a close that died left `orphan` still set, the outer arm closed the same
    runtime a second time, and that second raise replaced the first -- the
    caller got the close's exception instead of the `TranscriptionCanceled`
    this branch exists to deliver.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    closes: list[str] = []

    class Runtime:
        def close(self):
            # It has to *raise*: `_close_cached_transcriber` swallows
            # `Exception`, so with a close that succeeds the ordering of the
            # two statements cannot matter and the test proves nothing. A
            # first version of this test used a quiet close and passed under
            # its own mutation.
            closes.append("close")
            raise BaseException("close died")

    def _create(*_args, **_kwargs):
        # Shutdown observed *during* construction: the only way into that
        # branch, and the real sequence when the user quits mid-load.
        controller._shutdown_started = True
        return Runtime()

    monkeypatch.setattr("stt_app.controller.create_transcriber", _create)

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    try:
        # The close's own exception is what escapes -- it is a `BaseException`
        # and more urgent than the shutdown notice. What must not happen is a
        # *second* close of the same runtime.
        with pytest.raises(BaseException, match="close died"):
            controller._acquire_transcriber_runtime(settings)
    finally:
        controller._transcriber_runtime_lock.release()

    assert closes == ["close"], f"the runtime was closed {len(closes)} times"
    controller._shutdown_started = False
    controller.shutdown()
    _ = app


def test_a_lease_that_cannot_be_constructed_frees_the_shared_lock(monkeypatch):
    """The shared arm's half of the widened guard, which had no test either.

    Before the guard was widened, `close_on_release` and the
    `_TranscriberRuntimeLease` construction sat *below* the `try`, so a raise
    in either released nothing: `_transcriber_runtime_lock` stayed held for the
    process lifetime, every later preload and audio import blocked forever, and
    `_transcription_runtime_active()` stayed True so no deferred cache reset
    could run. The isolated arm has its own test; this is the shared one, which
    is the arm that actually holds the lock.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    class Runtime:
        pass

    monkeypatch.setattr(
        controller, "_get_or_create_transcriber", lambda *_a, **_k: Runtime()
    )

    def _explode(*_args, **_kwargs):
        raise BaseException("lease construction died")

    monkeypatch.setattr("stt_app.controller._TranscriberRuntimeLease", _explode)

    # No lock held here, so the acquisition takes the shared arm.
    with pytest.raises(BaseException, match="lease construction died"):
        controller._acquire_transcriber_runtime(settings)

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True, (
        "the shared runtime lock was never given back"
    )
    controller._transcriber_runtime_lock.release()
    assert controller._transcription_runtime_active() is False
    controller.shutdown()
    _ = app


def test_a_failed_capture_start_releases_the_lease_even_if_the_teardown_raises(
    monkeypatch,
):
    """The *second* capture-failure arm, which the sibling test never reaches.

    Both arms were widened together, but the existing test fails
    `_build_audio_capture`, which returns before `capture.start()` is ever
    called -- so reverting this arm's guard left the whole suite green.
    Reaching it needs the capture to be built successfully and then fail on
    `start()` with `AudioCaptureError`, which is what a microphone grabbed by
    another application actually does.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        model_size="small",
        mode="streaming",
    )
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: FakeStreamingTranscriber(),
    )

    class _RefusingCapture(FakeCapture):
        def start(self):
            raise AudioCaptureError("the microphone is in use by another program")

    monkeypatch.setattr(
        controller, "_build_audio_capture", lambda **_kwargs: _RefusingCapture()
    )

    def _explode_teardown(*_args, **_kwargs):
        raise RuntimeError("could not start the abort thread")

    monkeypatch.setattr(
        controller, "_teardown_pending_stream_connect", _explode_teardown
    )

    controller.toggle_recording()
    app.processEvents()

    assert overlay.states and overlay.states[-1][0] == "Error", (
        "the capture failure was never reported: the exception escaped the Qt "
        f"slot and left the overlay where it was: {overlay.states[-1:]}"
    )
    assert controller._transcription_runtime_active() is False, (
        "the runtime stayed marked in use after the capture failed"
    )
    acquired = controller._transcriber_runtime_lock.acquire(timeout=2.0)
    try:
        assert acquired is True, "the runtime lock was stranded"
    finally:
        if acquired:
            controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


def test_a_failed_streaming_capture_releases_the_lease_even_if_the_teardown_raises(
    monkeypatch,
):
    """The teardown was put *in front of* `release()`, which made this reachable.

    Before that change `runtime_lease.release()` was the first statement in
    the arm, so nothing could come between the failure and the release. The
    teardown reaches provider code (`abort_stream`) and starts a thread, and
    `Thread.start` raises `RuntimeError` when the process cannot create one --
    so a plain `Exception` was enough to strand `_transcriber_runtime_lock`
    for the process lifetime: every later preload and audio import blocks
    forever, and every dictation silently builds its own isolated runtime.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        model_size="small",
        mode="streaming",
    )
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: FakeStreamingTranscriber(),
    )

    def _explode_capture(*_args, **_kwargs):
        raise RuntimeError("microphone is gone")

    def _explode_teardown(*_args, **_kwargs):
        raise RuntimeError("could not start the abort thread")

    monkeypatch.setattr(controller, "_build_audio_capture", _explode_capture)
    monkeypatch.setattr(
        controller, "_teardown_pending_stream_connect", _explode_teardown
    )

    controller.toggle_recording()
    app.processEvents()

    assert overlay.states and overlay.states[-1][0] == "Error", (
        "the capture failure was never reported: the exception escaped the Qt "
        f"slot and left the overlay where it was: {overlay.states[-1:]}"
    )
    assert controller._transcription_runtime_active() is False, (
        "the runtime stayed marked in use after the capture failed"
    )
    acquired = controller._transcriber_runtime_lock.acquire(timeout=2.0)
    try:
        assert acquired is True, "the runtime lock was stranded"
    finally:
        if acquired:
            controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


def test_the_stream_connect_teardown_never_raises_into_its_caller(monkeypatch):
    """Every caller is an error path with a lease to release."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    class _ExplodingTranscriber:
        def abort_stream(self):
            raise BaseException("provider abort exploded")

    # No connect thread, so `_abort` runs inline -- the common case, because
    # the handshake has usually finished by the time the capture fails.
    controller._teardown_pending_stream_connect(_ExplodingTranscriber())

    controller.shutdown()
    _ = app


def test_a_canceled_preload_that_dies_with_a_base_exception_is_not_a_broken_model():
    """A cancel must not be persisted as a load failure.

    `_record_model_preload_result(key, generation, failure)` *stores* that
    string and `toggle_recording` reads it before every dictation, so the
    user who pressed Cancel got a hard "could not be loaded" error on their
    next recording instead of a retry. The `except Exception` arm checks for
    this; the `except BaseException` arm was copied from it without the check.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )
    done: list[tuple[int, bool, str]] = []
    controller.model_preload_done.connect(
        lambda generation, ok, message: done.append((generation, ok, message))
    )

    generation = controller._preload_generation

    def _explode(*_args, **_kwargs):
        # The cancel has to arrive *during* the load, which is the real
        # sequence: the user presses Cancel while the model is loading and the
        # load dies. Marking the generation canceled beforehand instead makes
        # the worker's own pre-acquire check return first, so this function is
        # never called and the arm under test never runs -- the test then
        # passes with or without the fix.
        controller._cancel_preload_generation(generation)
        raise BaseException("preload died")

    controller._acquire_transcriber_runtime = _explode  # type: ignore[assignment]
    key = controller._model_preload_key(settings)

    controller._preload_model_worker(settings, generation, key)

    assert done and done[0][1] is False
    assert "canceled" in done[0][2].lower(), done
    assert controller._model_preload_failure(settings) is None, (
        "a cancel was persisted as a broken model, so the next dictation "
        "re-raises it instead of retrying"
    )
    controller.shutdown()
    _ = app


def test_a_base_exception_in_the_stream_finalizer_still_resolves_the_session(
    monkeypatch,
):
    """The terminal signal sits after the `finally` here too.

    Without a last-resort arm the session never resolves: `_streaming_recording`
    stays True and every later hotkey press is refused with "Streaming
    transcript is still finalizing" until Cancel or a restart. `stop_stream()`
    drains a provider socket and runs its callbacks, which is the supplier.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size="small",
    )
    overlay = FakeOverlay()
    transcriber = FakeStreamingTranscriber(stop_raises=BaseException("socket died"))
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: transcriber,
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    terminal: list[tuple[str, object]] = []
    controller.transcription_failed.connect(
        lambda token, text: terminal.append(("failed", text))
    )
    controller.transcription_ready.connect(
        lambda token, text: terminal.append(("ready", text))
    )
    controller.transcription_canceled.connect(
        lambda token: terminal.append(("canceled", None))
    )

    controller.start_recording()
    app.processEvents()
    controller.stop_recording()
    for _ in range(60):
        app.processEvents()
        if terminal:
            break
        time.sleep(0.05)

    assert terminal, (
        "the streaming session never resolved: no terminal signal was emitted, "
        "so every later hotkey press is refused"
    )
    assert terminal[0][0] == "failed"
    controller.shutdown()
    _ = app


def test_a_failed_microphone_open_in_batch_mode_shows_an_error(monkeypatch):
    """The batch path built its capture outside any `try`.

    PySide6 prints the traceback and continues, so the app survived showing
    "Listening" -- "Starting dictation. Please wait..." -- forever, with no
    error text at all and every retry reproducing it.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    def _explode(*_args, **_kwargs):
        raise ValueError("could not read vad_energy_threshold")

    monkeypatch.setattr(controller, "_build_audio_capture", _explode)

    controller.start_recording()
    app.processEvents()

    assert overlay.states[-1][0] == "Error", (
        f"the overlay is stuck on {overlay.states[-1][0]!r} with no error text"
    )
    assert controller._audio_capture is None
    controller.shutdown()
    _ = app


def test_a_base_exception_in_the_preload_still_reports_the_preload_as_done(
    monkeypatch,
):
    """`model_preload_done` is emitted after the `except` arms, not in `finally`.

    Without a last-resort arm the preload never resolves, so `_preload_phase`
    keeps answering for a preload that ended -- breaking its documented "empty
    when none is running" contract -- and the recording-start notice names a
    phase forever.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    overlay = FakeOverlay()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)

    class _DyingTranscriber(FakeStreamingTranscriber):
        def preload_model(self):
            raise BaseException("preload died")

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _DyingTranscriber(),
    )
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    done: list[tuple[int, bool, str]] = []
    controller.model_preload_done.connect(
        lambda generation, ok, message: done.append((generation, ok, message))
    )

    generation = controller._preload_generation
    key = controller._model_preload_key(settings)
    controller._preload_model_worker(settings, generation, key)
    app.processEvents()

    assert done, "the preload never resolved: model_preload_done was not emitted"
    assert done[0][1] is False
    app.processEvents()
    assert controller._current_preload_phase() == "", (
        "a preload that ended still reports a phase: "
        f"{controller._current_preload_phase()!r}"
    )
    controller.shutdown()
    _ = app


def test_a_runtime_that_cannot_be_closed_is_still_evicted_from_the_cache():
    """A close that raises must not leave the dead runtime in the cache.

    `_close_cached_transcriber` swallows `Exception` but not `BaseException`,
    and the two statements that clear the cache sat *after* it -- so the same
    dead object was handed to every later acquisition and closed again on
    every reset. Not a one-off failure: the app was permanently unable to
    transcribe, one traceback per attempt.

    This is also the only eviction a *replaced* API key gets. `has_*_key` does
    not change when a key is swapped for a different value, so the identity is
    byte-identical and the reset is the whole invalidation -- a runtime holding
    a revoked credential went on serving requests.
    """
    controller, app = _make_controller()
    closes: list[str] = []

    class Runtime:
        def close(self):
            closes.append("close")
            raise _NotAnException("close died")

    controller._transcriber_cache = Runtime()
    controller._transcriber_cache_key = ("local", "small")

    assert controller._transcriber_runtime_lock.acquire(timeout=2.0) is True
    try:
        with pytest.raises(_NotAnException):
            controller._reset_transcriber_cache_locked()
    finally:
        controller._transcriber_runtime_lock.release()

    assert closes == ["close"], "the close was never attempted"
    assert controller._transcriber_cache is None, (
        "the runtime that could not be closed is still cached, so every later "
        "acquisition gets the same dead object"
    )
    assert controller._transcriber_cache_key is None
    controller.shutdown()
    _ = app


def test_a_failing_use_count_decrement_still_frees_the_admission_lock(monkeypatch):
    """The shared arm handed the two resources back as bare statements.

    The decrement came first and is the riskier of the two, so a raise from it
    stranded `_transcriber_runtime_lock` for the process lifetime -- the exact
    outcome the comment above that arm says it exists to make impossible. The
    isolated arm below it already used `try/finally` and says why.
    """
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, engine="local", model_size="small")
    controller, app = _make_controller(settings_store=FakeSettingsStore(settings))

    def _no_transcriber(_settings):
        raise RuntimeError("the runtime could not be built")

    def _explode_decrement():
        raise _NotAnException("the decrement died")

    monkeypatch.setattr(controller, "_get_or_create_transcriber", _no_transcriber)
    monkeypatch.setattr(
        controller, "_decrement_transcriber_runtime_count", _explode_decrement
    )

    with pytest.raises(_NotAnException):
        controller._acquire_transcriber_runtime(settings, allow_isolated=False)

    acquired = controller._transcriber_runtime_lock.acquire(timeout=2.0)
    try:
        assert acquired is True, (
            "the admission lock was stranded, so every later preload and audio "
            "import blocks forever"
        )
    finally:
        if acquired:
            controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


def test_a_failing_lock_release_still_gives_the_use_count_back(monkeypatch):
    """The other half of the same pair, in `_release_transcriber_runtime`.

    The count gates `_transcription_runtime_active()`, which blocks every
    deferred cache reset while it reads True -- so losing the decrement means
    a changed model or a replaced API key never takes effect again.
    """
    controller, app = _make_controller()

    class _HostileLock:
        def release(self):
            raise _NotAnException("release died")

    controller._increment_transcriber_runtime_count()
    assert controller._transcription_runtime_active() is True
    monkeypatch.setattr(controller, "_transcriber_runtime_lock", _HostileLock())

    with pytest.raises(_NotAnException):
        controller._release_transcriber_runtime(owns_shared_lock=True)

    assert controller._transcription_runtime_active() is False, (
        "the use count was never given back"
    )
    controller._shutdown_started = True
    _ = app


def test_a_failing_teardown_step_still_shuts_the_executors_down(monkeypatch):
    """`shutdown()` is wired to `aboutToQuit`, so this is the last chance.

    Every other teardown step in it carries its own guard; the last four
    statements did not, so a failure in the first skipped all three executor
    shutdowns and left the transcription, stream-finalize and preload workers
    running past application exit.
    """
    controller, app = _make_controller()
    shut: list[str] = []

    class _RecordingExecutor:
        def __init__(self, name):
            self._name = name

        def shutdown(self, wait=True, cancel_futures=False):
            shut.append(self._name)

    controller._executor = _RecordingExecutor("transcription")
    controller._stream_finalize_executor = _RecordingExecutor("stream")
    controller._preload_executor = _RecordingExecutor("preload")

    def _explode():
        raise _NotAnException("the streaming reset died")

    monkeypatch.setattr(controller, "_reset_streaming_state", _explode)

    controller.shutdown()

    assert shut == ["transcription", "stream", "preload"], (
        f"the executors were left running past shutdown: {shut}"
    )
    _ = app


def test_a_failing_cache_reset_after_resume_still_restarts_the_microphone(
    monkeypatch,
):
    """The three resume steps are independent and ran as one sequence.

    A failing cache reset therefore also cost the warm-microphone restart, and
    audio devices commonly change identity across suspend -- so the next
    recording attached to a stream opened against a device that no longer
    exists.
    """
    controller, app = _make_controller()
    ran: list[str] = []

    monkeypatch.setattr(
        controller, "refresh_hotkey_registration", lambda: ran.append("hotkeys")
    )

    def _explode():
        raise _NotAnException("the resume cache reset died")

    monkeypatch.setattr(
        controller, "_reset_resume_sensitive_transcriber_cache", _explode
    )
    monkeypatch.setattr(
        controller,
        "_restart_warm_microphone_stream_after_resume",
        lambda: ran.append("warm stream"),
    )

    controller.handle_system_resume()

    assert ran == ["hotkeys", "warm stream"], (
        f"a failing step took the others with it: {ran}"
    )
    controller.shutdown()
    _ = app


def test_a_worker_whose_diagnostics_die_still_releases_and_reports(monkeypatch):
    """Forty lines of diagnostics ran between the result and `release()`.

    Three `getattr` property reads off the transcriber, a `len`, a log call and
    the two hook clears, with `runtime_lease.release()` as the last statement.
    A raise from any of them stranded the admission lock for the process
    lifetime *and* skipped the terminal signal below the `finally`, leaving the
    overlay in Processing with no error and no Retry -- from an ordinary
    `Exception`, not only an interrupt.
    """
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    controller._executor = ImmediateExecutor()
    ready: list[tuple[int, str]] = []
    controller.transcription_ready.connect(
        lambda token, text: ready.append((token, text))
    )

    class Runtime:
        def transcribe_batch(self, wav):
            return "the dictated words"

        @property
        def runtime_device(self):
            raise RuntimeError("the device property exploded")

    def _lease(*_args, **_kwargs):
        controller._increment_transcriber_runtime_count()
        return controller_module._TranscriberRuntimeLease(
            controller,
            Runtime(),
            owns_shared_lock=False,
            close_on_release=False,
        )

    monkeypatch.setattr(controller, "_acquire_transcriber_runtime", _lease)

    settings_snapshot = AppSettings(engine="local", hotkey=FALLBACK_HOTKEY)
    controller._active_request_token = 1
    controller._transcribe_worker(1, b"audio", settings_snapshot)

    assert ready == [(1, "the dictated words")], (
        "the transcript was produced and then lost in the bookkeeping; the "
        f"overlay is still on {overlay.states[-1:]}"
    )
    assert controller._transcription_runtime_active() is False, (
        "the runtime stayed marked in use, so no deferred cache reset can run"
    )
    controller.shutdown()
    _ = app


def test_a_resume_teardown_evicts_the_runtime_even_when_its_close_dies():
    """The resume path is a second copy of the same eviction, and it drifted.

    It exists precisely because a GPU runtime may be unusable after a suspend,
    which is also when its `close()` is most likely to fail -- and with the
    close in front of the two clears, that left the dead runtime in the cache
    and the next dictation was handed it straight back.
    """
    controller, app = _make_controller()
    closes: list[str] = []

    class Runtime:
        model_size = "cohere-transcribe-03-2026"
        runtime_device = "webgpu"

        def close(self):
            closes.append("close")
            raise _NotAnException("close died after resume")

    controller._transcriber_cache = Runtime()
    controller._transcriber_cache_key = None

    with pytest.raises(_NotAnException):
        controller._reset_resume_sensitive_transcriber_cache()

    assert closes == ["close"], "the teardown branch was never reached"
    assert controller._transcriber_cache is None, (
        "the runtime that could not be closed is still cached after resume"
    )
    acquired = controller._transcriber_runtime_lock.acquire(timeout=2.0)
    try:
        assert acquired is True, "the admission lock was stranded"
    finally:
        if acquired:
            controller._transcriber_runtime_lock.release()
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("mode", ["batch", "streaming"])
@pytest.mark.parametrize(
    ("label", "repairable", "expected_refreshes"),
    [
        ("PortAudio is not answering", True, 1),
        ("the microphone is in use by another program", False, 0),
    ],
)
def test_a_capture_failure_re_enumerates_only_when_that_can_repair_it(
    monkeypatch, mode, label, repairable, expected_refreshes
):
    """A silent PortAudio is a state this app can undo; a busy mic is not.

    `try_refresh_input_devices` terminates PortAudio and returns False when
    the following initialize fails, leaving it down for the process lifetime
    -- after which *every* recording fails the same way and the microphone
    picker is empty. Re-enumerating initializes it again, so the repair turns
    a permanently deaf app into one failed recording. Requesting it for an
    unrelated failure would be the opposite mistake: tearing PortAudio down
    and back up because another program holds the microphone.

    Both capture-failure arms are driven, because the two are separate code
    and a guard added to one of them has already been missed before.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        engine="local",
        model_size="small",
        mode=mode,
    )
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
    )

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: FakeStreamingTranscriber(),
    )

    class _RefusingCapture(FakeCapture):
        def start(self):
            raise AudioCaptureError(label, audio_system_unavailable=repairable)

    monkeypatch.setattr(
        controller, "_build_audio_capture", lambda **_kwargs: _RefusingCapture()
    )
    refreshes: list[int] = []
    monkeypatch.setattr(
        controller,
        "request_audio_device_refresh",
        lambda: refreshes.append(1),
    )

    controller.toggle_recording()
    app.processEvents()

    assert overlay.states and overlay.states[-1][0] == "Error"
    assert overlay.states[-1][1] == label, (
        "the wording the user sees must be the one the capture raised"
    )
    assert len(refreshes) == expected_refreshes, (
        f"{mode}: {len(refreshes)} re-enumerations for {label!r}"
    )
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("lane", ["batch", "stream", "preload"])
def test_refused_thread_start_cannot_replay_work_on_the_next_submit(monkeypatch, lane):
    controller, app = _make_controller()
    calls = []
    runtime = FakeStreamingTranscriber()
    monkeypatch.setattr(
        controller_module, "create_transcriber", lambda *_a, **_kw: runtime
    )
    monkeypatch.setattr(
        runtime, "transcribe_batch", lambda data: calls.append(data) or "result"
    )
    executor = {
        "batch": controller._executor,
        "stream": controller._stream_finalize_executor,
        "preload": controller._preload_executor,
    }[lane]

    def refuse(_thread):
        raise RuntimeError("cannot start a worker thread")

    try:
        with monkeypatch.context() as blocked:
            blocked.setattr(threading.Thread, "start", refuse)
            if lane == "batch":
                controller._submit_batch_transcription(
                    b"RIFFaudio", AppSettings(engine="openai")
                )
                assert controller._last_failed_wav_bytes == b"RIFFaudio"
            elif lane == "stream":
                controller._active_stream_settings = AppSettings(engine="deepgram")
                controller._active_stream_transcriber = runtime
                controller._streaming_recording = True
                controller._submit_stream_finalize()
                assert runtime.aborted
            else:
                with pytest.raises(RuntimeError, match="cannot start"):
                    executor.submit(calls.append, "old")
        # The provider can now belong to another session.
        runtime.aborted = False
        executor.submit(calls.append, "new").result(timeout=3)
        app.processEvents()
        assert not runtime.stopped and not runtime.aborted
        assert calls == ["new"]
    finally:
        controller.shutdown()


class _RefusingExecutor:
    """An executor that cannot schedule anything.

    `ThreadPoolExecutor.submit` raises `RuntimeError` once the pool has been
    shut down, and again when the interpreter cannot start a worker thread.
    """

    def __init__(self, message="cannot schedule new futures after shutdown"):
        self.message = message

    def submit(self, *_args, **_kwargs):
        raise RuntimeError(self.message)

    def shutdown(self, *_args, **_kwargs):
        pass


def test_a_stream_finalize_that_cannot_be_scheduled_hands_the_runtime_back():
    """Nothing else would ever run the worker's `finally`.

    The job carries the live stream's runtime lease, so an unscheduled worker
    holds `_transcriber_runtime_lock` for the process lifetime: every later
    dictation silently builds its own isolated runtime, every preload waits
    forever for a lease nobody owns, and the queue row sits at "Processing"
    with no error and no Retry.
    """
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    try:
        controller._executor = _RefusingExecutor()
        controller._stream_finalize_executor = _RefusingExecutor()
        controller._increment_transcriber_runtime_count()
        lease = controller_module._TranscriberRuntimeLease(
            controller,
            object(),
            owns_shared_lock=False,
            close_on_release=False,
        )
        controller._active_stream_settings = AppSettings(engine="deepgram")
        controller._active_stream_transcriber = FakeStreamingTranscriber()
        controller._active_stream_runtime_lease = lease
        controller._streaming_recording = True

        controller._submit_stream_finalize()

        assert lease._released is True, "the runtime lease was never handed back"
        assert controller._transcription_runtime_active() is False
        assert controller._jobs == {}, "the queue row was left behind"
        assert controller._active_request_token is None
        assert overlay.states[-1][0] == "Error", overlay.states[-1:]
        assert controller._streaming_recording is False
    finally:
        controller.shutdown()
    _ = app


def test_a_batch_job_that_cannot_be_scheduled_is_reported():
    """Same shape without a lease: the row would sit at "Processing" forever.

    The audio still has to survive for a manual retry -- an unschedulable
    worker is exactly the case where the recording is the only copy.
    """
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    try:
        controller._executor = _RefusingExecutor()

        controller._submit_batch_transcription(
            b"RIFFaudio", AppSettings(engine="local")
        )

        assert controller._jobs == {}, "the queue row was left behind"
        assert controller._active_request_token is None
        assert overlay.states[-1][0] == "Error", overlay.states[-1:]
        assert controller._last_failed_wav_bytes == b"RIFFaudio", (
            "the only copy of the recording was dropped"
        )
    finally:
        controller.shutdown()
    _ = app


def test_a_failed_replacement_never_leaves_the_closed_runtime_cached(monkeypatch):
    """Evict before closing -- the rule docs/agents/controller-and-jobs.md states,
    at its third site.

    `create_transcriber` raises for a missing API key or an absent model, and
    the old runtime had already been closed by then while still installed as
    the cache under its old key. Switching back to the previous settings then
    handed that closed runtime straight to the next dictation.
    """
    controller, app = _make_controller()
    try:
        closed: list[str] = []

        class Runtime:
            def __init__(self, label):
                self.label = label

            def close(self):
                closed.append(self.label)

            def set_language_mode(self, mode):
                pass

        built: list[str] = []

        def _create(settings, **_kwargs):
            built.append(settings.model_size)
            if settings.model_size == "large-v3":
                raise RuntimeError("the model is not installed")
            return Runtime(settings.model_size)

        monkeypatch.setattr(controller_module, "create_transcriber", _create)
        small = AppSettings(engine="local", model_size="small")
        medium = AppSettings(engine="local", model_size="large-v3")

        first = controller._get_or_create_transcriber(small)
        assert isinstance(first, Runtime)

        with pytest.raises(RuntimeError):
            controller._get_or_create_transcriber(medium)

        assert closed == ["small"]
        assert controller._transcriber_cache is None, (
            "the closed runtime is still installed as the cache"
        )
        # The key has to go with it. `_local_model_preload_needed` reads the
        # key alone, so a stale one beside an empty cache answers "already
        # loaded" and no preload is started -- the next dictation then loads
        # the model on the transcription worker with no progress shown.
        #
        # Recording a successful preload first is what makes that reachable:
        # with no result stored the method returns True on its own (never
        # preloaded), so the assertion below held whether the key was cleared
        # or not.
        with controller._preload_result_lock:
            controller._preload_results[controller._model_preload_key(small)] = (
                controller._preload_generation,
                None,
            )
        assert controller._local_model_preload_needed(small) is True, (
            "an empty cache still reported the model as loaded"
        )

        again = controller._get_or_create_transcriber(small)
        assert again is not first, "a closed runtime was handed back"
        assert built == ["small", "large-v3", "small"]
    finally:
        controller.shutdown()
    _ = app


def test_an_empty_streaming_finalize_keeps_what_was_already_transcribed(tmp_path):
    """The third road to a wiped streaming transcript, and the last one open.

    An explicit abort and a dying stream runtime both rescue the live text
    before the reset wipes it. A finalize that returns nothing did not: the
    overlay said "No speech detected", history got no entry, Copy had nothing,
    and the whole dictation existed only as the part already pasted into the
    document. Reachable when a provider's `stop_stream` returns an empty
    string after a socket problem, which is exactly when the live text is the
    only copy left.
    """
    history = TranscriptHistoryStore(tmp_path / "history.json")
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    controller, app = _make_controller(
        overlay=overlay,
        text_inserter=inserter,
        history_store=history,
    )
    try:
        controller._active_session_mode = "streaming"
        controller._stream_committed_text = "der erste teil"
        controller._stream_live_text = "der erste teil und der zweite"
        controller._stream_last_partial_text = "der erste teil und der zweite"
        controller._target_window_handle = 555
        controller._target_focus_signature = (555, 556, 557)

        controller._on_transcription_ready("")

        assert [entry.text for entry in history.load()] == [
            "der erste teil und der zweite"
        ], "the live transcript was not saved anywhere"
        assert controller._last_transcript == "der erste teil und der zweite"
        assert overlay.states[-1][0] == "Done"
        assert "No speech detected" not in overlay.states[-1][1]
        # The tail past what was already pasted still has to be inserted.
        assert inserter.calls[-1][0] == " und der zweite", inserter.calls
    finally:
        controller.shutdown()
    _ = app


def test_a_streaming_session_that_really_said_nothing_still_reports_it(caplog):
    """The other direction: no live text means no rescue and no history entry."""
    overlay = FakeOverlay()
    controller, app = _make_controller(overlay=overlay)
    try:
        controller._active_session_mode = "streaming"

        with caplog.at_level(logging.INFO, logger="test.controller"):
            controller._on_transcription_ready("")

        assert overlay.states[-1] == ("Done", "No speech detected.")
        # And it must not claim to have kept anything.
        assert "streaming_finalize_empty" not in caplog.text, caplog.text
    finally:
        controller.shutdown()
    _ = app


def test_repaste_refuses_when_no_foreign_window_is_known():
    """`None` is the honest answer, and it must not become "paste anyway".

    `get_foreground_window` returns `None` while one of our own tool windows
    holds the foreground and nothing foreign has been remembered yet -- a fresh
    session whose first action is the tray menu. Pasting then went to our own
    hidden host window and still reported "Done".
    """
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    focus_helper.current = None
    focus_helper.current_focus = None
    focus_helper.current_caret = None
    controller, app = _make_controller(
        overlay=overlay,
        text_inserter=inserter,
        window_focus_helper=focus_helper,
    )
    controller._last_transcript = "hello again"
    before = list(inserter.calls)
    revealed = overlay.reveal_calls

    controller.repaste_last_transcript()

    assert inserter.calls == before, "it pasted with no known target"
    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "No window to insert into" in detail
    # `show_overlay_error` reveals the overlay itself; a second reveal from
    # the refusal restarted its timer here and, during a session, brought a
    # "Listening" overlay to the front for an error the tray carried.
    assert overlay.reveal_calls == revealed + 1, "the refusal revealed twice"
    controller.shutdown()
    _ = app


# ---------------------------------------------------------------------------
# The overlay's Insert action re-pastes what failed, not the last transcript
# ---------------------------------------------------------------------------


def _streaming_session_with_a_pasted_prefix(*, inserter):
    """A live streaming dictation whose first half already reached the document."""
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
        model_size="small",
        mode="streaming",
        silence_gate_enabled=False,
    )
    overlay = FakeOverlay()
    focus_helper = FakeWindowFocusHelper()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        text_inserter=inserter,
        window_focus_helper=focus_helper,
    )
    controller._active_session_mode = "streaming"
    controller._streaming_recording = True
    controller._stream_text_state.committed_text = "erster teil"
    controller._stream_text_state.live_text = "erster teil"
    controller._target_window_handle = 123
    controller._target_focus_signature = None
    return controller, app, overlay, focus_helper


def test_the_overlay_insert_re_pastes_only_the_text_that_failed():
    """A streaming finalize inserts the tail past `committed_text`; so must Insert.

    The Error state's Insert action was wired to `repaste_last_transcript`,
    which reads `_last_transcript` -- the whole dictation. Measured: the
    finalize inserted ' zweiter teil', the overlay offered Insert for exactly
    that text, and pressing it pasted 'erster teil zweiter teil' on top of the
    'erster teil' already in the document.
    """
    inserter = FakeTextInserter()
    controller, app, overlay, _focus = _streaming_session_with_a_pasted_prefix(
        inserter=inserter
    )
    inserter.should_fail = True

    controller._on_transcription_ready("erster teil zweiter teil")

    failed_text = inserter.calls[-1][0]
    assert failed_text == " zweiter teil"
    state, _detail = overlay.states[-1]
    assert state == "Error"
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    assert overlay.state_kwargs[-1]["copy_text"] == failed_text
    assert controller._last_transcript == "erster teil zweiter teil"

    inserter.should_fail = False
    controller.insert_failed_text()

    assert inserter.calls[-1][0] == failed_text
    assert overlay.states[-1] == ("Done", failed_text)
    controller.shutdown()
    _ = app


def test_a_refused_recording_start_keeps_the_insert_offer():
    """The offer was cleared on the statement after `_recording_start_in_progress`
    -- before any of the branches that decide whether a recording starts. A
    refused start records nothing, yet it retired the offer and repainted the
    overlay without it, so after a failed streaming-tail insert one refused
    hotkey press left the tail reachable only through the whole-dictation
    re-paste, which pastes on top of the prefix already in the document."""
    inserter = FakeTextInserter()
    controller, app, overlay, _focus = _streaming_session_with_a_pasted_prefix(
        inserter=inserter
    )
    inserter.should_fail = True
    controller._on_transcription_ready("erster teil zweiter teil")
    assert controller._insert_action_text == " zweiter teil"

    # Streaming mode on a batch-only model: a refusal that needs no preload.
    controller._settings = replace(
        controller._settings, mode="streaming", model_size="parakeet-tdt-0.6b-v3"
    )
    controller.start_recording()

    assert controller._audio_capture is None, "the start was not refused"
    assert controller._insert_action_text == " zweiter teil"
    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Streaming is not available" in detail
    assert "Still not inserted" in detail
    assert " zweiter teil" in detail
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    assert overlay.state_kwargs[-1]["copy_text"] == " zweiter teil"

    inserter.should_fail = False
    controller.insert_failed_text()

    assert inserter.calls[-1][0] == " zweiter teil"
    controller.shutdown()
    _ = app


def test_a_refusal_with_nothing_pending_paints_only_the_refusal():
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(
                hotkey=FALLBACK_HOTKEY,
                mode="streaming",
                model_size="parakeet-tdt-0.6b-v3",
            )
        ),
    )
    overlay = controller._overlay
    controller.start_recording()

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Streaming is not available" in detail
    # Named as the pickers name it, and with where to change it: the raw
    # settings id matched nothing on screen.
    assert "Parakeet" in detail and "parakeet-tdt-0.6b-v3" not in detail
    assert "Settings" in detail
    assert "Still not inserted" not in detail
    assert "error_action" not in overlay.state_kwargs[-1]
    controller.shutdown()
    _ = app


def _post_paste_failure(inserter):
    """Make the fake inserter fail *after* the paste keystroke went out."""
    from stt_app.text_inserter import TextMayHaveBeenPastedError

    def insert_text_with_options(
        text, target_hwnd=None, paste_mode="auto", restore_clipboard=True, **_kwargs
    ):
        inserter.calls.append((text, target_hwnd, paste_mode))
        raise TextMayHaveBeenPastedError(
            "The text was pasted but the clipboard could not be restored."
        )

    inserter.insert_text_with_options = insert_text_with_options


def _failed_tail_offer(inserter):
    """A streaming finalize whose tail insert failed before the paste."""
    controller, app, overlay, _focus = _streaming_session_with_a_pasted_prefix(
        inserter=inserter
    )
    inserter.should_fail = True
    controller._on_transcription_ready("erster teil zweiter teil")
    assert controller._insert_action_text == " zweiter teil"
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    inserter.should_fail = False
    return controller, app, overlay


def _refuse_a_start(controller):
    """Streaming mode on a batch-only model: a refusal that needs no preload."""
    controller._settings = replace(
        controller._settings, mode="streaming", model_size="parakeet-tdt-0.6b-v3"
    )
    controller.start_recording()
    assert controller._audio_capture is None, "the start was not refused"


def _stage_a_running_job(controller):
    """A queued batch transcription is the foreground job, so the overlay
    queue has a row whose X and the Clear button both reach the cancel
    writers."""
    job = controller_module._TranscriptionJob(
        token=99,
        engine="local",
        model="parakeet-tdt-0.6b-v3",
        mode="batch",
        settings=controller.settings,
        target_handle=123,
        target_signature=None,
    )
    controller._jobs[99] = job
    controller._active_request_token = 99


class _RunningPreload:
    def done(self):
        return False

    def cancel(self):
        return True


def _stage_a_running_preload(controller):
    controller._preload_future = _RunningPreload()


def test_a_refusal_does_not_re_arm_an_insert_the_paste_may_have_delivered():
    """The paste keystroke went out and only the clipboard restore failed:
    the overlay said "most likely inserted; check the target window" and
    withheld Insert. One refused start then said "Still not inserted" about
    the same text and offered a button that pasted it a second time."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)

    _post_paste_failure(inserter)
    controller.insert_failed_text()
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
    assert controller._insert_action_text == " zweiter teil"
    pasted_before = len(inserter.calls)

    _refuse_a_start(controller)

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Streaming is not available" in detail
    assert "Still not inserted" not in detail
    assert "check the target window" in detail
    assert " zweiter teil" in detail, "the text must stay readable and copyable"
    assert overlay.state_kwargs[-1]["copy_text"] == " zweiter teil"
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
    # Nothing on the overlay pastes it again.
    controller.insert_failed_text()
    assert len(inserter.calls) == pasted_before + 1, (
        "insert_failed_text is the button's slot; the button is hidden, but "
        "the slot itself still pastes what it is asked to"
    )
    controller.shutdown()
    _ = app


def test_a_refusal_keeps_the_offer_a_queued_insert_withheld_after_its_paste():
    """The background arm: a queued transcript whose insert failed after the
    paste keystroke sets the offer text with no Insert action. A refusal
    must not upgrade that to Insert."""
    inserter = FakeTextInserter()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, model_size="parakeet-tdt-0.6b-v3")
        ),
        text_inserter=inserter,
    )
    overlay = controller._overlay
    controller._last_insert_may_have_pasted = True
    job = controller_module._TranscriptionJob(
        token=7,
        engine="local",
        model="parakeet-tdt-0.6b-v3",
        mode="batch",
        settings=controller.settings,
        target_handle=123,
        target_signature=None,
    )
    assert controller._report_background_insertion_failure(job, "transcript A")
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
    assert controller._insert_action_text == "transcript A"

    _refuse_a_start(controller)

    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
    assert overlay.state_kwargs[-1]["copy_text"] == "transcript A"
    assert "check the target window" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_a_resume_that_changes_nothing_leaves_a_finished_result_alone():
    """`refresh_hotkey_registration` re-registers after every wake from
    sleep and 500 ms after the two "open recordings folder" buttons. With
    nothing changed it painted "Idle" over a Done transcript and over the
    Error whose Insert button is the only way to recover a failed streaming
    tail -- and the resume path reveals the overlay right afterwards."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    # `run()` registers at startup; the session helper never called it, and
    # the first registration is itself a change. Register without painting.
    assert controller._register_all_global_hotkeys()
    painted = len(overlay.states)

    controller.refresh_hotkey_registration()

    assert len(overlay.states) == painted, "nothing changed, nothing to repaint"
    assert overlay.states[-1][0] == "Error"
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    controller.shutdown()
    _ = app


def test_a_resume_that_changes_the_registration_keeps_the_insert_offer():
    """When the registration state does change the idle line is repainted --
    and a pending offer rides along in it instead of being wiped."""
    from stt_app.config import FALLBACK_HOTKEYS

    preferred = FALLBACK_HOTKEYS[0]
    inserter = FakeTextInserter()
    settings = AppSettings(
        hotkey=preferred,
        keep_transcript_in_clipboard=False,
        model_size="small",
        mode="streaming",
        silence_gate_enabled=False,
    )
    manager = _BusyAfterResumeHotkeyManager()
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        hotkey_manager=manager,
        overlay=overlay,
        text_inserter=inserter,
        window_focus_helper=FakeWindowFocusHelper(),
    )
    controller.refresh_hotkey_registration()
    controller._active_session_mode = "streaming"
    controller._streaming_recording = True
    controller._stream_text_state.committed_text = "erster teil"
    controller._stream_text_state.live_text = "erster teil"
    controller._target_window_handle = 123
    controller._target_focus_signature = None
    inserter.should_fail = True
    controller._on_transcription_ready("erster teil zweiter teil")
    assert controller._insert_action_text == " zweiter teil"

    manager.busy = {preferred}
    controller.refresh_hotkey_registration()

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert controller._active_hotkey in detail
    assert "used by another program" in detail
    assert "Still not inserted" in detail
    assert " zweiter teil" in detail
    assert overlay.state_kwargs[-1]["copy_text"] == " zweiter teil"
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "repaint",
    [
        "idle_line",
        "hotkey_error_line",
        "cancel_hotkey_error_line",
        "overlay_hotkey_error_line",
        "repaste_hotkey_error_line",
        "nothing_to_cancel",
        "transcription_canceled",
        "model_ready",
        "preload_canceled",
        "preload_failed_canceled",
        "preload_failed",
        "no_window_to_insert_into",
        "queue_row_cancel",
        "clear_queue",
        "preload_start",
        "copy_notice",
        "edit_no_transcript",
        "edit_no_history_entry",
        "edit_update_failed",
        "retry_refusal",
        "cancel_preload",
        "edit_success",
    ],
)
def test_a_status_repaint_keeps_the_pending_insert_offer(repaint, monkeypatch):
    """Every status writer that is not a session result keeps the offer on
    screen: the idle line after a save (and the hotkey-error line it paints
    instead when a registration failed), "Nothing to cancel.", each of the
    preload's four end-of-preload lines, and the re-paste refusals. Each of
    these hid the Insert button while the text stayed pending, and the
    button is the only entry point to inserting a failed streaming tail
    without the prefix."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)

    if repaint == "idle_line":
        # Registered, as after `run()`: the plain idle line is what paints.
        assert controller._register_all_global_hotkeys()
        controller.show_idle_status()
    elif repaint == "hotkey_error_line":
        # Never registered: `show_idle_status` paints the hotkey error.
        controller.show_idle_status()
    elif repaint == "cancel_hotkey_error_line":
        assert controller._register_all_global_hotkeys()
        controller._cancel_hotkey_registration_ok = False
        controller._cancel_hotkey_notice = "Cancel hotkey is busy."
        controller.show_idle_status()
    elif repaint == "overlay_hotkey_error_line":
        assert controller._register_all_global_hotkeys()
        controller._show_overlay_hotkey_registration_ok = False
        controller._show_overlay_hotkey_notice = "Overlay hotkey is busy."
        controller.show_idle_status()
    elif repaint == "repaste_hotkey_error_line":
        assert controller._register_all_global_hotkeys()
        controller._repaste_hotkey_registration_ok = False
        controller._repaste_hotkey_notice = "Re-paste hotkey is busy."
        controller.show_idle_status()
    elif repaint == "nothing_to_cancel":
        controller.cancel_current_action()
    elif repaint == "transcription_canceled":
        # A queued transcription is running; Cancel stops it and paints
        # "Transcription canceled." -- through the painter, like the rest.
        controller._active_request_token = 99
        controller.cancel_current_action()
        assert "Transcription canceled." in overlay.states[-1][1]
    elif repaint == "model_ready":
        with controller._preload_result_lock:
            generation = controller._preload_generation
        controller._on_model_preload_done(generation, True, "loaded")
    elif repaint == "preload_canceled":
        with controller._preload_result_lock:
            generation = controller._preload_generation
        controller._preload_cancel_requested = True
        controller._on_model_preload_done(generation, False, "stopped")
    elif repaint == "preload_failed_canceled":
        with controller._preload_result_lock:
            generation = controller._preload_generation
        controller._finish_canceled_preload(
            controller._model_preload_key(controller._settings),
            generation,
            "Model download canceled before it finished.",
        )
    elif repaint == "preload_failed":
        with controller._preload_result_lock:
            generation = controller._preload_generation
        controller._on_model_preload_done(
            generation, False, "Model could not be loaded: no such file."
        )
    elif repaint == "no_window_to_insert_into":
        controller._window_focus_helper.current = None
        controller._window_focus_helper.current_focus = None
        controller._window_focus_helper.current_caret = None
        controller.insert_failed_text()
    elif repaint == "queue_row_cancel":
        _stage_a_running_job(controller)
        controller.cancel_queued_transcription(controller._active_request_token)
        assert "Transcription canceled." in overlay.states[-1][1]
    elif repaint == "clear_queue":
        _stage_a_running_job(controller)
        controller.clear_transcription_queue()
        assert "Transcription canceled." in overlay.states[-1][1]
    elif repaint == "preload_start":
        # A save that changes the model starts a preload, whose first line
        # is painted before any worker runs.
        store = controller._settings_store
        store._settings = replace(store._settings, model_size="large-v3")
        controller.on_settings_changed()
        assert "Loading selected model..." in overlay.states[-1][1]
    elif repaint == "copy_notice":
        controller.show_overlay_notice("Last transcript copied to clipboard.")
        assert "Last transcript copied to clipboard." in overlay.states[-1][1]
    elif repaint == "edit_no_transcript":
        controller._last_transcript = ""
        assert controller.edit_last_transcript(None) is False
        assert "No transcript available to edit." in overlay.states[-1][1]
    elif repaint == "edit_no_history_entry":
        monkeypatch.setattr(
            "stt_app.transcript_edit_dialog.TranscriptEditDialog.get_text",
            staticmethod(lambda parent, text: "edited"),
        )
        controller._last_history_entry = None
        assert controller.edit_last_transcript(None) is False
        assert "No saved history entry" in overlay.states[-1][1]
    elif repaint == "edit_update_failed":
        monkeypatch.setattr(
            "stt_app.transcript_edit_dialog.TranscriptEditDialog.get_text",
            staticmethod(lambda parent, text: "edited"),
        )
        controller._last_history_entry = object()
        controller._history_store.update_entry_text = lambda entry, text: 0
        assert controller.edit_last_transcript(None) is False
        assert "could not be updated" in overlay.states[-1][1]
    elif repaint == "retry_refusal":
        controller._last_failed_wav_bytes = None
        assert controller.retry_last_transcription() is False
        assert "No failed transcription to retry." in overlay.states[-1][1]
    elif repaint == "cancel_preload":
        _stage_a_running_preload(controller)
        controller.cancel_current_action()
        assert "Canceling model download..." in overlay.states[-1][1]
    elif repaint == "edit_success":
        # The overlay Edit button's confirmation is no more a session
        # result than its three refusals, which were routed while it was
        # not. (There is no tray Edit action.)
        monkeypatch.setattr(
            "stt_app.transcript_edit_dialog.TranscriptEditDialog.get_text",
            staticmethod(lambda parent, text: "korrigierter text"),
        )
        assert controller._last_history_entry is not None
        controller._history_store.update_entry_text = lambda entry, text: 1
        assert controller.edit_last_transcript(None) is True
        # The edit rewrote words already in the window, so the tail it
        # leaves cannot be told: the offer keeps its text and says why.
        assert controller._last_transcript == "korrigierter text"
        assert overlay.states[-1][1].startswith("Transcript edited in history.")

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Still not inserted" in detail
    assert " zweiter teil" in detail
    assert overlay.state_kwargs[-1]["copy_text"] == " zweiter teil"
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    # And the button still pastes exactly the tail.
    controller._window_focus_helper.current = 987
    controller._window_focus_helper.current_focus = 654
    controller._window_focus_helper.current_caret = 321
    controller.insert_failed_text()
    assert inserter.calls[-1][0] == " zweiter teil"
    assert controller._insert_action_text == ""
    controller.shutdown()
    _ = app


def test_a_status_repaint_with_nothing_pending_is_unchanged():
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(AppSettings(hotkey=FALLBACK_HOTKEY)),
    )
    overlay = controller._overlay
    assert controller._register_all_global_hotkeys()
    controller.show_idle_status()
    assert overlay.states[-1][0] == "Idle"
    assert "error_action" not in overlay.state_kwargs[-1]
    controller.cancel_current_action()
    assert overlay.states[-1] == ("Done", "Nothing to cancel.")
    controller.shutdown()
    _ = app


def test_the_preload_progress_repaints_the_offer_and_leaves_a_result_alone():
    """The progress poll skips a Done or Error result on screen, and the
    offer is an Error: painted behind that guard, a pending insert froze
    the progress line for the whole download. The poll repaints only the
    Error the painter itself wrote, progress first and the offer after it,
    and a failed transcription's Error stays as it is."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    _stage_a_running_preload(controller)
    controller._preload_progress_detail = lambda: "Downloading model... approx. 45%"
    controller._paint_status_keeping_offer("Processing", "Loading selected model...")

    controller._on_preload_progress_poll()

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert detail.startswith("Downloading model... approx. 45%")
    assert "Still not inserted" in detail
    assert " zweiter teil" in detail
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

    overlay.set_state("Error", "Transcription failed: boom")
    controller._on_preload_progress_poll()
    assert overlay.states[-1] == ("Error", "Transcription failed: boom")
    controller.shutdown()
    _ = app


def test_the_tray_re_paste_still_pastes_the_whole_transcript_after_a_failed_finalize():
    """The tray action and the re-paste hotkey mean "the last transcript"."""
    inserter = FakeTextInserter()
    controller, app, _overlay, _focus = _streaming_session_with_a_pasted_prefix(
        inserter=inserter
    )
    inserter.should_fail = True
    controller._on_transcription_ready("erster teil zweiter teil")

    inserter.should_fail = False
    controller.repaste_last_transcript()

    assert inserter.calls[-1][0] == "erster teil zweiter teil"
    controller.shutdown()
    _ = app


def test_the_overlay_insert_falls_back_to_the_last_transcript_when_nothing_failed():
    """With no failed insert on record, Insert behaves like the tray action."""
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    focus_helper = FakeWindowFocusHelper()
    controller, app = _make_controller(
        overlay=overlay, text_inserter=inserter, window_focus_helper=focus_helper
    )
    controller._last_transcript = "hello again"

    controller.insert_failed_text()

    assert inserter.calls[-1] == ("hello again", focus_helper.current_caret, "auto")
    assert overlay.states[-1] == ("Done", "hello again")
    controller.shutdown()
    _ = app


def test_a_successful_re_paste_retires_the_failed_insert_offer():
    """Once the failed text is in the document, Insert must not offer it again."""
    inserter = FakeTextInserter()
    controller, app, _overlay, _focus = _streaming_session_with_a_pasted_prefix(
        inserter=inserter
    )
    inserter.should_fail = True
    controller._on_transcription_ready("erster teil zweiter teil")
    inserter.should_fail = False
    controller.insert_failed_text()
    assert inserter.calls[-1][0] == " zweiter teil"

    controller.insert_failed_text()

    assert inserter.calls[-1][0] == "erster teil zweiter teil"
    controller.shutdown()
    _ = app


def test_a_new_recording_retires_the_failed_insert_offer(monkeypatch):
    """A failed insert from one dictation must not be pasted after the next one.

    Batch settings so the recording start needs no stream; the failed insert
    is produced through the real error arm of `_insert_text_at_target`.
    """
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
        engine="local",
        mode="batch",
    )
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        text_inserter=inserter,
    )
    controller._last_transcript = "erster teil zweiter teil"
    inserter.should_fail = True
    assert (
        controller._insert_text_at_target(" zweiter teil", restore_focus=True) is False
    )
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    inserter.should_fail = False

    controller.start_recording()
    controller.cancel_current_action()
    controller.insert_failed_text()

    assert inserter.calls[-1][0] == "erster teil zweiter teil"
    controller.shutdown()
    _ = app


def test_the_overlay_insert_after_a_background_failure_pastes_what_is_displayed():
    """A stale offer from an earlier failed insert must not outlive a newer one.

    Reachable without a new recording in between: a streaming finalize insert
    fails (Insert offers its tail), then the cancel hotkey's "nothing to
    cancel" path flushes a queued older job whose insert fails too. The
    overlay now displays that job's transcript, so Insert must paste exactly
    that -- not the tail of the previous failure.
    """
    overlay = FakeOverlay()
    inserter = FakeTextInserter()
    controller, app = _make_controller(overlay=overlay, text_inserter=inserter)
    try:
        controller._last_transcript = "erster teil zweiter teil"
        inserter.should_fail = True
        assert (
            controller._insert_text_at_target(" zweiter teil", restore_focus=True)
            is False
        )
        job = controller._register_transcription_job(
            controller._next_request_token(),
            AppSettings(hotkey=FALLBACK_HOTKEY),
            "batch",
        )
        controller._report_background_insertion_failure(job, "der transkript")
        assert overlay.states[-1][0] == "Error"
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
        assert overlay.state_kwargs[-1]["copy_text"] == "der transkript"

        inserter.should_fail = False
        controller.insert_failed_text()

        assert inserter.calls[-1][0] == "der transkript"
    finally:
        controller.shutdown()
    _ = app


class _PostPasteFailsFor(FakeTextInserter):
    """Fails after the paste keystroke for one text, succeeds for the rest."""

    def __init__(self, fail_for):
        super().__init__()
        self.fail_for = fail_for

    def insert_text_with_options(
        self,
        text,
        target_hwnd=None,
        paste_mode="auto",
        restore_clipboard=True,
        **_kwargs,
    ):
        from stt_app.text_inserter import TextMayHaveBeenPastedError

        self.calls.append((text, target_hwnd, paste_mode))
        if text == self.fail_for:
            raise TextMayHaveBeenPastedError(
                "Text was pasted but the clipboard restore failed."
            )
        return True


class _SwitchableInserter(FakeTextInserter):
    """`should_fail` fails before the paste keystroke, `post_paste` after it."""

    post_paste = False

    def insert_text_with_options(
        self,
        text,
        target_hwnd=None,
        paste_mode="auto",
        restore_clipboard=True,
        **_kwargs,
    ):
        from stt_app.text_inserter import (
            TextInsertionError,
            TextMayHaveBeenPastedError,
        )

        self.calls.append((text, target_hwnd, paste_mode))
        if self.post_paste:
            raise TextMayHaveBeenPastedError(
                "Text was pasted but the clipboard restore failed."
            )
        if self.should_fail:
            raise TextInsertionError("failed insert")
        return True


def _queued_job(controller, token, handle):
    return controller_module._TranscriptionJob(
        token=token,
        engine="local",
        model="parakeet-tdt-0.6b-v3",
        mode="batch",
        settings=controller.settings,
        target_handle=handle,
        target_signature=None,
    )


def test_a_later_paste_in_the_same_flush_does_not_re_arm_a_withheld_offer():
    """`_last_insert_may_have_pasted` is per insert attempt; the offer outlives
    it. One flush pastes two queued transcripts into two windows: the first
    fails after its paste keystroke (offer recorded, Insert withheld), the
    second succeeds and resets the flag -- and every status writer then
    offered an Insert that pasted the first transcript a second time
    (measured through nine writers). The offer carries its own flag."""
    inserter = _PostPasteFailsFor("Der erste Absatz.")
    overlay = FakeOverlay()
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(
                hotkey=FALLBACK_HOTKEY,
                keep_transcript_in_clipboard=False,
                model_size="parakeet-tdt-0.6b-v3",
            )
        ),
        overlay=overlay,
        text_inserter=inserter,
        window_focus_helper=FakeWindowFocusHelper(),
    )
    first = _queued_job(controller, 1, 111)
    second = _queued_job(controller, 2, 222)
    controller._jobs[1] = first
    controller._jobs[2] = second
    controller._deferred_background_results = [
        (first, "Der erste Absatz."),
        (second, "Der zweite Absatz."),
    ]

    controller._flush_deferred_background_results()

    assert [call[0] for call in inserter.calls] == [
        "Der erste Absatz.",
        "Der zweite Absatz.",
    ]
    assert controller._insert_action_text == "Der erste Absatz."
    assert controller._last_insert_may_have_pasted is False
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE

    controller.show_overlay_notice("Last transcript copied to clipboard.")

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "check the target window" in detail
    assert "Still not inserted" not in detail
    assert "Der erste Absatz." in detail
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
    controller.shutdown()
    _ = app


def test_another_transcripts_post_paste_failure_leaves_a_pending_offer_its_button():
    """The mirror image. The offer is a streaming tail that never reached a
    window (Insert offered). While a queued job still owns the overlay, a
    different queued transcript fails after its paste keystroke: the
    background report returns early without touching the offer, but the
    per-attempt flag is now True -- and the next status writer called the
    tail "possibly inserted already" and hid the only button that pastes it
    without the prefix."""
    inserter = _SwitchableInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    _stage_a_running_job(controller)
    assert controller._overlay_session_active()
    inserter.post_paste = True
    other = _queued_job(controller, 7, 555)
    inserted, claimed = controller._insert_background_transcription(
        other, "ein anderer text"
    )
    inserter.post_paste = False
    assert (inserted, claimed) == (False, False)
    assert controller._insert_action_text == " zweiter teil"
    assert controller._last_insert_may_have_pasted is True

    controller.cancel_queued_transcription(99)

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Still not inserted" in detail
    assert " zweiter teil" in detail
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    controller.shutdown()
    _ = app


def test_the_offers_own_re_paste_failing_after_the_keystroke_withholds_insert():
    """The one insert that does change the offer's flag is a re-paste of the
    offer itself: the text most likely in the document now is the offer's."""
    inserter = _SwitchableInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    inserter.post_paste = True

    controller.insert_failed_text()
    inserter.post_paste = False
    controller.show_overlay_notice("Last transcript copied to clipboard.")

    detail = overlay.states[-1][1]
    assert "check the target window" in detail
    assert " zweiter teil" in detail
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
    controller.shutdown()
    _ = app


def test_the_progress_line_names_the_cancel_hotkey_while_the_offer_holds_the_slot():
    """With an Insert offer pending the progress line is painted as an Error
    whose action slot holds Insert (or a disabled Cancel), so "Use Cancel to
    abort download." named a button that was not on screen for the length of
    a multi-gigabyte fetch. The cancel hotkey still reaches the preload;
    without one -- none configured, or its registration failed -- nothing
    on the overlay does, and the tray's Cancel, which every configuration
    has, is named instead of leaving the fetch with no way out on screen."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    assert controller._register_all_global_hotkeys()
    _stage_a_running_preload(controller)
    hotkey = controller._settings.cancel_hotkey
    assert hotkey
    # The preload's start line: the poll repaints only the painter's own
    # Error, and here it repaints it with the real progress detail.
    controller._paint_status_keeping_offer("Processing", "Loading selected model...")

    controller._on_preload_progress_poll()

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Use Cancel" not in detail
    assert f"Press {hotkey} to abort download." in detail
    assert "Still not inserted" in detail

    controller._settings = replace(controller._settings, cancel_hotkey="")
    controller._on_preload_progress_poll()
    detail = overlay.states[-1][1]
    assert "Press " not in detail
    assert (
        "waits for this model. Use the tray's Cancel current action to abort "
        "download.\n\nStill not inserted"
    ) in detail

    controller._settings = replace(controller._settings, cancel_hotkey=hotkey)
    controller._cancel_hotkey_registration_ok = False
    controller._on_preload_progress_poll()
    detail = overlay.states[-1][1]
    assert f"Press {hotkey}" not in detail
    assert "Use the tray's Cancel current action to abort download." in detail
    controller._cancel_hotkey_registration_ok = True

    controller._retire_insert_offer()
    overlay.set_state("Processing", "Loading selected model...")
    controller._on_preload_progress_poll()
    assert overlay.states[-1][1].endswith("Use Cancel to abort download.")
    controller.shutdown()
    _ = app


def test_the_progress_poll_leaves_an_offer_the_user_is_reading_alone():
    """`set_state` scrolls an Error back to the top and `setText` drops the
    selection, so the poll's 600 ms repaint of the offer made reading or
    selecting the pending transcript impossible for the length of the
    download (measured on the real overlay: scrolled to 134, back to 0;
    a selection, gone). Scrolled or selected, the offer is left alone."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    _stage_a_running_preload(controller)
    controller._preload_progress_detail = lambda: "Downloading model... approx. 45%"
    controller._paint_status_keeping_offer("Processing", "Loading selected model...")
    painted = len(overlay.states)

    overlay.detail_is_being_read = True
    controller._on_preload_progress_poll()
    assert len(overlay.states) == painted

    overlay.detail_is_being_read = False
    controller._on_preload_progress_poll()
    assert len(overlay.states) == painted + 1
    assert overlay.states[-1][1].startswith("Downloading model... approx. 45%")
    controller.shutdown()
    _ = app


def test_clearing_the_offer_from_the_overlay_dismisses_it():
    """The overlay's Clear wrote Idle without the controller learning of it,
    so the dismissed offer came straight back: repainted by the poll 600 ms
    later during a preload, and re-offered by every later status writer."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    _stage_a_running_preload(controller)
    controller._preload_progress_detail = lambda: "Downloading model... approx. 45%"
    controller._paint_status_keeping_offer("Processing", "Loading selected model...")

    # A Clear on a different Error leaves an offer the user has not seen.
    controller.on_overlay_detail_cleared("some other transcript")
    assert controller._insert_action_text == " zweiter teil"

    # What `OverlayUI.clear_detail_text` does, then what it reports.
    overlay.set_state("Idle", "Press Ctrl+Alt+Space to dictate.")
    controller.on_overlay_detail_cleared(" zweiter teil")

    assert controller._insert_action_text == ""
    controller._on_preload_progress_poll()
    assert overlay.states[-1] == ("Processing", "Downloading model... approx. 45%")
    controller.show_overlay_notice("Last transcript copied to clipboard.")
    assert "Still not inserted" not in overlay.states[-1][1]
    assert "error_action" not in overlay.state_kwargs[-1]
    controller.shutdown()
    _ = app


def test_the_progress_poll_leaves_a_transcription_in_flight_alone():
    """Changing the model in Settings while a dictation is still transcribing
    starts a preload beside the running job. After `stop_recording` there is
    no capture and no stream, only the request token, and the poll painted
    the download progress over "Transcribing audio..." -- with an offer
    pending, as a red Error."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    _stage_a_running_preload(controller)
    _stage_a_running_job(controller)
    overlay.set_state("Processing", "Transcribing audio...")
    controller._preload_progress_detail = lambda: "Downloading model... approx. 45%"

    controller._on_preload_progress_poll()

    assert overlay.states[-1] == ("Processing", "Transcribing audio...")
    controller.shutdown()
    _ = app


def test_the_trays_re_paste_of_the_whole_dictation_marks_the_tail_offer():
    """The offer is the streaming tail; the tray's "Insert transcript again"
    pastes the whole dictation, which carries it. Equality was the test, so
    that re-paste failing after its keystroke left the offer's own flag
    False and the next repaint armed Insert for words that had just gone out
    (measured: the tail reached the inserter three times)."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    assert controller._last_transcript == "erster teil zweiter teil"

    _post_paste_failure(inserter)
    controller.repaste_last_transcript()

    assert inserter.calls[-1][0] == "erster teil zweiter teil"
    assert controller._insert_offer_may_have_pasted is True
    controller.show_overlay_notice("Last transcript copied to clipboard.")
    detail = overlay.states[-1][1]
    assert "check the target window" in detail
    assert " zweiter teil" in detail
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("failure", [RuntimeError, MemoryError])
def test_a_completion_tone_that_cannot_start_a_thread_is_only_logged(
    monkeypatch, failure
):
    """`Thread.start` raises when the interpreter cannot create another
    thread (`RuntimeError`, or `MemoryError` when the stack cannot be
    allocated). Raised out of the deferred flush's success arm -- the tone is
    the last statement of a paste that already landed -- it reported the
    pasted transcript as not inserted and armed Insert, which pasted it a
    second time (measured through the flush and the overlay's Insert)."""
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        completion_beep_enabled=True,
        completion_beep_tone="high",
    )
    controller, app = _make_controller(settings_store=FakeSettingsStore(settings))

    class _RefusingThread(_ImmediateThread):
        def start(self):
            raise failure("can't start new thread")

    monkeypatch.setattr("stt_app.controller.threading.Thread", _RefusingThread)

    controller._play_completion_beep()

    controller.shutdown()
    _ = app


def test_a_canceled_preload_names_the_partials_it_could_not_remove(monkeypatch):
    """The Local tab's drain has said which partials are still in use since
    c911b55; the preload road ignored the same triple and painted "Model
    preload canceled." over gigabytes a scanner still held. The note is
    keyed by generation, so a retired preload's note cannot describe the
    current one's cancel."""
    controller, app = _make_controller()
    overlay = controller._overlay
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")

    class _Process:
        returncode = None

        def poll(self):
            return None

        def communicate(self):
            return "", ""

    def _start(model_name, model_dir=""):
        controller._preload_cancel_requested = True
        return _Process()

    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models",
        lambda _model_dir="": [],
    )
    monkeypatch.setattr("stt_app.controller.start_model_download_process", _start)
    monkeypatch.setattr(
        "stt_app.controller.terminate_model_download_process", lambda process: None
    )
    from stt_app.transcriber.local_faster_whisper import IncompleteCleanup

    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.cleanup_incomplete_model_download",
        lambda model_name, model_dir="", **_kwargs: IncompleteCleanup(0, 0, 2),
    )

    with pytest.raises(RuntimeError, match="Model download canceled"):
        controller._download_model_for_preload(settings)

    generation = controller._preload_generation
    assert controller._preload_cleanup_notes == {
        generation: " 2 incomplete files could not be removed: still in use."
    }
    controller._on_model_preload_done(generation, False, "Model download canceled.")
    assert overlay.states[-1] == (
        "Done",
        "Model preload canceled. 2 incomplete files could not be removed: still in use.",
    )
    assert controller._preload_cleanup_notes == {}
    controller.shutdown()
    _ = app


def test_the_progress_poll_leaves_a_progress_line_the_user_is_reading_alone():
    """The gate applied only to the offer the painter wrote; with no offer
    pending -- the ordinary download -- the poll painted Processing every
    600 ms over the user's own selection in its progress line (measured on
    the real overlay: the selection gone after one poll)."""
    controller, app = _make_controller()
    overlay = controller._overlay
    _stage_a_running_preload(controller)
    controller._preload_progress_detail = lambda: "Downloading model... approx. 45%"
    controller._paint_status_keeping_offer(
        "Processing", "Downloading model... approx. 44%", compact=False
    )
    painted = len(overlay.states)

    overlay.detail_is_being_read = True
    controller._on_preload_progress_poll()
    assert len(overlay.states) == painted

    overlay.detail_is_being_read = False
    controller._on_preload_progress_poll()
    assert overlay.states[-1] == ("Processing", "Downloading model... approx. 45%")
    controller.shutdown()
    _ = app


def test_a_queued_transcript_that_contains_the_tails_words_does_not_mark_the_offer():
    """Whether a paste carries the offer was once a substring test with no
    word boundary, asked by every insert. A queued transcript that merely
    contains the tail's words -- "Milch und Brot" for a tail " und",
    "Wochenende" for " ende" -- failing after its keystroke marked the tail
    as possibly pasted, and every later repaint withheld Insert for words
    that had reached no window (measured on the real painter). Only the
    re-paste roads can carry it at all (`_repaste_carries_offer`)."""
    inserter = _SwitchableInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    _stage_a_running_job(controller)
    inserter.post_paste = True
    other = _queued_job(controller, 7, 555)
    controller._insert_background_transcription(
        other, "der zweiter teil des films war besser"
    )
    inserter.post_paste = False
    assert controller._insert_action_text == " zweiter teil"
    assert controller._insert_offer_may_have_pasted is False

    controller.cancel_queued_transcription(99)

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "Still not inserted" in detail
    assert "check the target window" not in detail
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    controller.shutdown()
    _ = app


def test_a_queued_transcript_that_ends_with_the_tails_words_does_not_mark_it_either():
    """The suffix rule alone would still mark the tail for a queued
    transcript that happens to end with its words; the mark is reserved
    for the two roads that paste the offer on purpose, the overlay's
    Insert and the tray's re-paste."""
    inserter = _SwitchableInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    _stage_a_running_job(controller)
    inserter.post_paste = True
    other = _queued_job(controller, 7, 555)
    controller._insert_background_transcription(other, "und dann der zweiter teil")
    inserter.post_paste = False
    assert controller._insert_offer_may_have_pasted is False

    controller.cancel_queued_transcription(99)

    assert "Still not inserted" in overlay.states[-1][1]
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    controller.shutdown()
    _ = app


def test_a_re_paste_that_did_not_carry_the_offer_keeps_it_pending():
    """`_repaste`'s success arm retired the offer unconditionally. A queued
    streaming job that fails rescues its partial into `_last_transcript`,
    so the tray's "Insert transcript again" then pastes text the offer is
    no part of -- and its success took the tail's Insert away while the
    tail had reached no window (measured: the overlay's Insert then pasted
    the unrelated text). The offer stays, painted under the Done line."""
    inserter = FakeTextInserter()
    controller, app, overlay = _failed_tail_offer(inserter)
    controller._last_transcript = "ein voellig anderer diktat text"

    controller.repaste_last_transcript()

    assert inserter.calls[-1][0] == "ein voellig anderer diktat text"
    assert controller._insert_action_text == " zweiter teil"
    state, detail = overlay.states[-1]
    assert state == "Error"
    assert detail.startswith("ein voellig anderer diktat text")
    assert "Still not inserted" in detail
    assert overlay.state_kwargs[-1]["copy_text"] == " zweiter teil"
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

    controller.insert_failed_text()

    assert inserter.calls[-1][0] == " zweiter teil"
    assert controller._insert_action_text == ""
    assert overlay.states[-1] == ("Done", " zweiter teil")
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("final_text", "tail", "last_transcript"),
    [
        (
            "erster teil zweiter teil",
            " zweiter teil",
            "der zweiter teil des films war besser",
        ),
        ("erster teil ende", " ende", "Schoenes Wochenende"),
    ],
)
def test_a_re_paste_that_merely_contains_the_tails_letters_does_not_carry_it(
    final_text, tail, last_transcript
):
    """Carried means the offer is the pasted text or its last words. A
    queued streaming job that fails rescues its partial into
    `_last_transcript`, so the tray's re-paste can paste a dictation that
    contains the tail's words in the middle, or a word that merely ends
    with its letters ("Wochenende" for " ende"). Neither delivers the tail:
    a success keeps the offer, and a failure after the keystroke does not
    mark it as possibly pasted."""
    inserter = FakeTextInserter()
    controller, app, overlay, _focus = _streaming_session_with_a_pasted_prefix(
        inserter=inserter
    )
    inserter.should_fail = True
    controller._on_transcription_ready(final_text)
    assert controller._insert_action_text == tail
    inserter.should_fail = False
    controller._last_transcript = last_transcript

    controller.repaste_last_transcript()

    assert inserter.calls[-1][0] == last_transcript
    assert controller._insert_action_text == tail
    assert "Still not inserted" in overlay.states[-1][1]
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

    _post_paste_failure(inserter)
    controller.repaste_last_transcript()

    assert controller._insert_offer_may_have_pasted is False
    assert controller._insert_action_text == tail
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("explicit_cancel", [False, True])
def test_preload_discards_finished_staging_only_on_explicit_cancel(
    monkeypatch, tmp_path, explicit_cancel
):
    from stt_app.transcriber.local_faster_whisper import download_destination_dir

    controller, _ = _make_controller()
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY, model_size="large-v3", model_dir=str(tmp_path)
    )
    root = download_destination_dir(settings.model_size, settings.model_dir)
    assert root is not None
    staged = root / "snapshots" / "stt-test" / ".cache" / "stt-pinned" / "model.bin"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"finished")
    partial = root / "unfinished.incomplete"
    partial.write_bytes(b"partial")
    controller._preload_future = concurrent.futures.Future()

    def start_worker(*_args):
        if explicit_cancel:
            assert controller._cancel_model_preload_if_running()
        else:
            controller._settings = replace(settings, engine="openai")
            controller.on_settings_changed()
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(controller, "reload_settings", lambda **_kwargs: None)
    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models",
        lambda _model_dir="": [],
    )
    monkeypatch.setattr("stt_app.controller.start_model_download_process", start_worker)
    monkeypatch.setattr(
        "stt_app.controller.terminate_model_download_process", lambda _process: None
    )
    try:
        with pytest.raises(RuntimeError, match="Model download canceled"):
            controller._download_model_for_preload(
                settings, generation=controller._preload_generation
            )
        assert not partial.exists()
        assert staged.exists() == (not explicit_cancel)
    finally:
        controller.shutdown()


def _download_leaving_held_partials(controller, monkeypatch, *, explicit_cancel):
    """Run `_download_model_for_preload` into a cancel whose cleanup could
    not remove two partials. `explicit_cancel` is the hotkey/tray road; the
    other road is the Settings save that cancels the generation."""
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")

    class _Process:
        returncode = None

        def poll(self):
            return None

        def communicate(self):
            return "", ""

    def _start(model_name, model_dir=""):
        if explicit_cancel:
            controller._preload_cancel_requested = True
        else:
            controller._cancel_preload_generation(controller._preload_generation)
        return _Process()

    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.find_cached_models",
        lambda _model_dir="": [],
    )
    monkeypatch.setattr("stt_app.controller.start_model_download_process", _start)
    monkeypatch.setattr(
        "stt_app.controller.terminate_model_download_process", lambda process: None
    )
    from stt_app.transcriber.local_faster_whisper import IncompleteCleanup

    monkeypatch.setattr(
        "stt_app.transcriber.local_faster_whisper.cleanup_incomplete_model_download",
        lambda model_name, model_dir="", **_kwargs: IncompleteCleanup(0, 0, 2),
    )
    with pytest.raises(RuntimeError, match="Model download canceled"):
        controller._download_model_for_preload(settings)
    return controller._preload_generation


def test_a_settings_save_that_leaves_local_names_the_partials_a_scanner_holds(
    monkeypatch,
):
    """`_on_model_preload_done` has two arms that tell the user the preload
    was canceled, and only the explicit-cancel arm appended the note. The
    other is what a Settings save that switches to a remote engine reaches:
    it cancels the running generation without bumping it and without
    `_preload_cancel_requested`, so the worker's "Model download canceled."
    arrived through the failure arm and the held partials went unmentioned
    (measured on both roads, one flag apart)."""
    controller, app = _make_controller()
    overlay = controller._overlay
    generation = _download_leaving_held_partials(
        controller, monkeypatch, explicit_cancel=False
    )
    assert controller._preload_cancel_requested is False

    controller._finish_canceled_preload(
        controller._model_preload_key(controller._settings),
        generation,
        "Model download canceled.",
    )

    assert overlay.states[-1] == (
        "Done",
        "Model download canceled. 2 incomplete files could not be removed: still in use.",
    )
    assert controller._preload_cleanup_notes == {}
    controller.shutdown()
    _ = app


def test_a_model_switch_logs_the_partials_the_retired_preload_left(monkeypatch, caplog):
    """A different local model chosen in Settings retires the generation, so
    its completion is stale and paints nothing -- the new preload's progress
    line owns the overlay. The count was popped and discarded with it; it is
    logged now, so a scanner holding gigabytes of partials is on record."""
    controller, app = _make_controller()
    overlay = controller._overlay
    generation = _download_leaving_held_partials(
        controller, monkeypatch, explicit_cancel=False
    )
    with controller._preload_result_lock:
        controller._preload_generation += 1
    painted = len(overlay.states)

    with caplog.at_level(logging.WARNING, logger="test.controller"):
        controller._on_model_preload_done(generation, False, "Model download canceled.")

    assert len(overlay.states) == painted
    assert controller._preload_cleanup_notes == {}
    assert "2 incomplete files could not be removed: still in use." in caplog.text
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("phase", "action"),
    [
        (controller_module._PRELOAD_PHASE_QUEUED, "abort the preload"),
        (controller_module._PRELOAD_PHASE_LOAD, "abort loading"),
    ],
)
def test_the_queued_and_load_phase_lines_name_the_way_out(monkeypatch, phase, action):
    """Two of the five progress lines carried no abort sentence. With an
    Insert offer pending the action slot holds Insert, so during the queued
    phase (minutes behind another model's load) and the load phase (every
    preload) the overlay showed neither a Cancel button nor a sentence
    naming one -- the state d470380 fixed for the download line, on the two
    lines it did not touch (measured on all five). Cancel reaches both."""
    controller, app, _overlay, _settings = _preloading_controller(monkeypatch)
    controller._preload_target_model = "large-v3-turbo"
    controller._preload_phase = (controller._preload_generation, phase)

    detail = controller._preload_progress_detail()
    assert detail.endswith(f" Use Cancel to {action}.")

    controller._insert_action_text = " zweiter teil"
    assert controller._register_all_global_hotkeys()
    hotkey = controller._settings.cancel_hotkey
    assert hotkey
    detail = controller._preload_progress_detail()
    assert detail.endswith(f" Press {hotkey} to {action}.")
    controller.shutdown()
    _ = app


def test_a_transcript_with_a_gap_keeps_its_recording():
    """A split remote recording whose empty part left a gap marker is
    delivered, but its recording is marked failed rather than completed: the
    marker tells the user to listen to that stretch, and with `save_last_wav`
    off (the default) a completed recording is deleted."""
    store = _StoreWithIds("rec-G")
    controller, app = _make_controller(last_recording_store=store)
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(5, settings, "batch")
    controller._active_request_token = 5

    controller._on_transcription_ready(
        "erster teil [no text returned for 0:16-0:31] dritter teil",
        request_token=5,
    )

    assert store.completed_ids == []
    assert store.failed_ids == ["rec-G"]
    assert controller._last_transcript.startswith("erster teil")
    controller.shutdown()
    _ = app


def test_a_queued_transcript_with_a_gap_keeps_its_recording():
    store = _StoreWithIds("rec-Q")
    controller, app = _make_controller(last_recording_store=store)
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    job = controller._register_transcription_job(6, settings, "batch")

    controller._mark_last_recording_completed(
        job, "[no text returned for 3:00-6:00] rest"
    )
    controller._mark_last_recording_completed(job, "complete text")

    assert store.failed_ids == ["rec-Q"]
    assert store.completed_ids == ["rec-Q"]
    controller.shutdown()
    _ = app


def _import_the_last_recording_with_a_gap(monkeypatch, tmp_path):
    """The Import tab transcribes the managed last recording and the remote
    transcript comes back with a gap marker. Returns the controller, the app,
    the fake store, the recordings folder (a setting, so that nothing is
    written outside the test's folder) and the result."""
    last_path = tmp_path / "last_recording.wav"
    last_path.write_bytes(b"RIFF")
    last_recording_store = FakeLastRecordingStore(str(last_path))
    last_recording_store._available = True
    last_recording_store.recording_id = "rec-I"
    recordings = tmp_path / "recordings"
    controller, app = _make_controller(
        last_recording_store=last_recording_store,
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, recordings_dir=str(recordings))
        ),
    )

    class _FakeTranscriber:
        def transcribe_batch(self, _path):
            return "erster teil [no text returned for 3:00-6:00] rest"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )
    return controller, app, last_recording_store, recordings, last_path


def test_an_imported_last_recording_with_a_gap_is_kept(monkeypatch, tmp_path):
    """Kept in a copy in the recordings folder that the entry links, like a
    dictation's: the managed recording is one slot the next dictation
    replaces. The slot then completes as for any success."""
    controller, app, last_recording_store, recordings, last_path = (
        _import_the_last_recording_with_a_gap(monkeypatch, tmp_path)
    )

    ok, text = controller.transcribe_audio_file(str(last_path))

    assert ok is True
    assert "[no text returned for 3:00-6:00]" in text
    [entry] = controller._history_store.load()
    kept = Path(entry.source_audio_path)
    assert kept.parent == recordings
    assert kept.read_bytes() == b"RIFF"
    assert last_recording_store.completed == 1
    assert last_recording_store.failed == []
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "failure",
    [OSError("disk full"), RuntimeError("unexpected")],
    ids=["oserror", "runtimeerror"],
)
def test_an_imported_last_recording_with_a_gap_stays_managed_when_the_copy_fails(
    monkeypatch, tmp_path, failure
):
    """The copy failed, by the disk or by anything else: nothing is linked,
    the import still delivers its transcript, and the managed recording stays
    kept (marked failed)."""
    controller, app, last_recording_store, recordings, last_path = (
        _import_the_last_recording_with_a_gap(monkeypatch, tmp_path)
    )

    def _refuse(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(controller._unfinished_recording_store, "save", _refuse)

    ok, _text = controller.transcribe_audio_file(str(last_path))

    assert ok is True
    [entry] = controller._history_store.load()
    assert entry.source_audio_path == ""
    assert not recordings.exists()
    assert last_recording_store.completed == 0
    assert last_recording_store.failed == [
        controller_module._GAP_KEPT_RECORDING_MESSAGE
    ]
    controller.shutdown()
    _ = app


def _refuse_the_history_write(controller):
    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    controller._history_store.add_entry = _refuse  # type: ignore[method-assign]


def test_an_imported_last_recording_whose_entry_was_refused_leaves_its_audio_to_the_slot(
    monkeypatch, tmp_path
):
    """No entry links the gap's copy, so nothing leads to it, and the next
    import would add a second one under a numbered name. The slot is marked
    failed and keeps the audio, and the copy is deleted."""
    controller, app, last_recording_store, recordings, last_path = (
        _import_the_last_recording_with_a_gap(monkeypatch, tmp_path)
    )
    _refuse_the_history_write(controller)

    ok, _text = controller.transcribe_audio_file(str(last_path))

    assert ok is False
    assert list(recordings.iterdir()) == []
    assert list(controller._unfinished_recording_store.directory.iterdir()) == []
    assert last_recording_store.completed == 0
    assert last_recording_store.failed == [
        controller_module._TRANSCRIPT_NOT_SAVED_REASON
    ]
    controller.shutdown()
    _ = app


def test_an_imported_last_recording_whose_entry_was_refused_keeps_the_copy_the_slot_refused(
    monkeypatch, tmp_path, caplog
):
    """The slot holds another recording by now (its mark does not take), so the
    copy is the only audio: it stays -- as an unfinished recording the next
    start offers, since its transcript is in no History entry (2026-11-25) --
    and the log names it."""
    caplog.set_level(logging.WARNING)
    controller, app, last_recording_store, recordings, last_path = (
        _import_the_last_recording_with_a_gap(monkeypatch, tmp_path)
    )
    _refuse_the_history_write(controller)
    monkeypatch.setattr(last_recording_store, "mark_failed", lambda *_a, **_k: False)

    ok, _text = controller.transcribe_audio_file(str(last_path))

    assert ok is False
    assert not recordings.exists() or not any(recordings.iterdir())
    [kept] = controller._unfinished_recording_store.list_recordings()
    assert kept.path.read_bytes() == b"RIFF"
    assert str(kept.path) in caplog.text
    controller.shutdown()
    _ = app


def test_an_imported_file_whose_entry_was_refused_leaves_the_users_file_alone(
    monkeypatch, tmp_path
):
    """Negative control: only a copy the controller made is deleted. A file the
    user picked is linked as itself and is never touched."""
    audio = tmp_path / "from-the-user.wav"
    audio.write_bytes(b"RIFF")
    controller, app = _make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, recordings_dir=str(tmp_path / "rec"))
        )
    )

    class _FakeTranscriber:
        def transcribe_batch(self, _path):
            return "erster teil [no text returned for 3:00-6:00] rest"

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _settings, **_kwargs: _FakeTranscriber(),
    )
    _refuse_the_history_write(controller)

    ok, _text = controller.transcribe_audio_file(str(audio))

    assert ok is False
    assert audio.read_bytes() == b"RIFF"
    controller.shutdown()
    _ = app


def test_a_background_transcript_with_a_gap_keeps_its_recording():
    """End to end through the background delivery: a newer session owns the
    overlay, the older job's result carries a gap marker."""
    store = _StoreWithIds("rec-B")
    controller, app = _make_controller(last_recording_store=store)
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(7, settings, "batch")
    store.recording_id = "rec-N"
    controller._register_transcription_job(8, settings, "batch")
    controller._active_request_token = 8

    controller._on_transcription_ready(
        "[no text returned for 0:00-0:31] rest", request_token=7
    )

    assert store.completed_ids == []
    assert store.failed_ids == ["rec-B"]
    controller.shutdown()
    _ = app


def test_a_paced_foreground_transcript_with_a_gap_keeps_its_recording():
    """The paste-queue road marks the recording with the delivered text too.

    A foreground result that waits for the previous paste's restore window
    still paints Done and marks its recording at once; a gap marker in it
    must keep that recording (failed) exactly as on the direct road.
    """
    store = _StoreWithIds("rec-P")
    controller, app = _make_controller(last_recording_store=store)
    controller._text_inserter.paste_pace_remaining_s = lambda: 1.0
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, model_size="small")
    controller._register_transcription_job(7, settings, "batch")
    controller._active_request_token = 7

    controller._on_transcription_ready(
        "erster teil [no text returned for 0:16-0:31] dritter teil",
        request_token=7,
    )

    assert controller._deferred_background_results, "the paste was not paced"
    assert store.completed_ids == []
    assert store.failed_ids == ["rec-P"]
    controller.shutdown()
    _ = app
