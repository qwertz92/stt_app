"""Ownership of a streaming provider during abort and failed microphone start."""

from concurrent.futures import Future
from threading import Event

import pytest
from conftest import FakeCapture, FakeSettingsStore, make_controller

from stt_app.audio_capture import AudioCaptureError
from stt_app.config import FALLBACK_HOTKEY
from stt_app.settings_store import AppSettings


def _make_streaming_controller():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    return make_controller(settings_store=FakeSettingsStore(settings))


@pytest.mark.parametrize("end_recording", ["cancel", "provider failure"])
def test_a_live_teardown_does_not_send_old_buffered_audio_into_the_next_stream(
    monkeypatch, end_recording
):
    starting = Event()
    allow_start = Event()
    pushing = Event()
    allow_push = Event()
    providers = []
    old_audio = b"\x01\x00"
    new_audio = b"\x02\x00"

    class Provider:
        def __init__(self):
            self.sessions = []
            self.current = None

        def start_stream(self, *, on_partial, on_error):
            self.current = []
            self.sessions.append(self.current)
            if self is providers[0] and len(self.sessions) == 1:
                starting.set()
                assert allow_start.wait(5)

        def push_audio_chunk(self, chunk, *, block_timeout_s=None):
            if chunk == old_audio:
                pushing.set()
                assert allow_push.wait(5)
            if self.current is not None:
                self.current.append(chunk)

        def abort_stream(self):
            self.current = None

    def make_provider(*_args, **_kwargs):
        provider = Provider()
        providers.append(provider)
        return provider

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr("stt_app.controller.create_transcriber", make_provider)
    controller, app = _make_streaming_controller()
    old_connect = None
    try:
        controller.start_recording()
        old_connect = controller._stream_connect_thread
        assert starting.wait(3)
        controller._audio_capture.chunk_callback(old_audio)
        allow_start.set()
        assert pushing.wait(3)

        if end_recording == "cancel":
            controller.cancel_current_action()
        else:
            controller._on_stream_runtime_failed(
                controller._stream_session_token, "The connection failed."
            )
        assert controller._audio_capture is None

        controller.start_recording()
        next_connect = controller._stream_connect_thread
        next_connect.join(timeout=3)
        assert not next_connect.is_alive(), "the new start waited for the old flush"
        controller._audio_capture.chunk_callback(new_audio)
        next_provider = controller._active_stream_transcriber

        allow_push.set()
        old_connect.join(timeout=3)
        assert not old_connect.is_alive()
        assert next_provider.sessions[-1] == [new_audio]
        assert next_provider is not providers[0]
        assert not controller._transcriber_runtime_lock.locked()
        app.processEvents()
    finally:
        allow_start.set()
        allow_push.set()
        if old_connect is not None:
            old_connect.join(timeout=3)
        controller.shutdown()


@pytest.mark.parametrize("handshake_pending", [False, True])
def test_failed_microphone_start_keeps_runtime_until_its_aborted_worker_finishes(
    monkeypatch, handshake_pending
):
    start_entered = Event()
    allow_start = Event()
    worker_done = Future()
    aborted = Event()
    controller, app = _make_streaming_controller()
    connect_thread = None

    class Provider:
        def start_stream(self, *, on_partial, on_error):
            start_entered.set()
            if handshake_pending:
                assert allow_start.wait(5)

        def abort_stream(self):
            aborted.set()
            return worker_done

    class RefusingCapture(FakeCapture):
        def start(self):
            nonlocal connect_thread
            connect_thread = controller._stream_connect_thread
            assert start_entered.wait(3)
            if not handshake_pending:
                connect_thread.join(timeout=3)
                assert not connect_thread.is_alive()
            raise AudioCaptureError("The microphone could not open.")

    monkeypatch.setattr("stt_app.controller.AudioCapture", RefusingCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_args, **_kw: Provider()
    )
    try:
        controller.start_recording()
        assert controller._audio_capture is None
        allow_start.set()
        connect_thread.join(timeout=3)
        assert not connect_thread.is_alive()
        assert aborted.is_set()
        assert controller._transcriber_runtime_lock.locked()
        worker_done.set_result(None)
        assert not controller._transcriber_runtime_lock.locked()
        app.processEvents()
    finally:
        allow_start.set()
        if connect_thread is not None:
            connect_thread.join(timeout=3)
        if not worker_done.done():
            worker_done.set_result(None)
        controller.shutdown()


@pytest.mark.parametrize("after_stop", [False, True])
def test_stream_audio_cancel_is_published_before_recording_cleanup(
    monkeypatch, after_stop
):
    finalizing = Event()
    finish = Event()
    while_saving = []

    class Provider:
        cancellation = None

        def set_stream_audio_cancellation(self, cancellation):
            self.cancellation = cancellation

        def start_stream(self, *, on_partial, on_error):
            pass

        def stop_stream(self):
            finalizing.set()
            assert finish.wait(3)
            return ""

        def abort_stream(self):
            pass

    provider = Provider()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: provider
    )
    controller, _app = _make_streaming_controller()
    try:
        controller.start_recording()
        controller._stream_connect_thread.join(timeout=3)

        if after_stop:
            controller.stop_recording()
            assert finalizing.wait(3)
            assert (
                provider.cancellation is not None
                and not provider.cancellation.requested()
            )
            monkeypatch.setattr(
                controller,
                "_mark_job_recording_canceled",
                lambda *_a, **_k: while_saving.append(
                    provider.cancellation.requested()
                ),
            )
        else:
            monkeypatch.setattr(
                controller,
                "_save_recording_artifacts",
                lambda *_a: (
                    while_saving.append(provider.cancellation.requested()) or ""
                ),
            )

        controller.cancel_current_action()
        assert while_saving == [True]
    finally:
        finish.set()
        controller.shutdown()


def test_confirmed_quit_publishes_stream_abort_before_controller_cleanup(monkeypatch):
    canceled = Event()

    class Provider:
        def set_stream_audio_cancellation(self, cancellation):
            cancellation.on_cancel(canceled.set)

        def start_stream(self, *, on_partial, on_error):
            pass

        def abort_stream(self):
            pass

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: Provider()
    )
    controller, _app = _make_streaming_controller()
    try:
        controller.start_recording()
        controller._stream_connect_thread.join(timeout=3)
        assert not canceled.is_set()

        controller.begin_transcription_shutdown()

        assert canceled.is_set()
        assert controller._audio_capture is not None
    finally:
        controller.shutdown()
