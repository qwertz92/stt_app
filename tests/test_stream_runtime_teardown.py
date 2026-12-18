"""Ownership of a streaming provider during abort and failed microphone start."""

import json
from concurrent.futures import Future
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from conftest import FakeCapture, FakeSettingsStore, make_controller

from stt_app.audio_capture import AudioCaptureError
from stt_app.config import FALLBACK_HOTKEY
from stt_app.last_recording_store import LastRecordingStore
from stt_app.settings_store import AppSettings
from stt_app.transcriber import deepgram_provider, elevenlabs_realtime, soniox_stream
from stt_app.transcriber.assemblyai_provider import AssemblyAITranscriber
from stt_app.transcriber.base import TranscriptionCanceled, TranscriptionError
from stt_app.transcriber.elevenlabs_provider import ElevenLabsTranscriber
from stt_app.transcriber.soniox_provider import SonioxTranscriber
from stt_app.transcript_history import TranscriptHistoryStore
from stt_app.unfinished_recordings import UnfinishedRecordingStore


def _make_streaming_controller():
    settings = AppSettings(hotkey=FALLBACK_HOTKEY, mode="streaming", model_size="small")
    return make_controller(settings_store=FakeSettingsStore(settings))


def _quit_after_replacing_canceled_recording(
    controller, job, last_recording, unfinished, *, expected_wav
):
    controller.start_recording()
    controller._stream_connect_done.result(timeout=3)
    replacement = b"RIFF newer dictation"
    controller._audio_capture._wav_bytes = replacement
    controller.stop_recording()
    assert last_recording.audio_path.read_bytes() == replacement
    assert not job.future.done()
    controller.begin_transcription_shutdown()
    controller.preserve_transcription_on_shutdown()
    kept = unfinished.find(job.source_recording_id)
    if expected_wav is None:
        assert kept is None
    else:
        assert kept is not None
        assert kept.path.read_bytes() == expected_wav


def test_cancel_before_failed_finalizer_cleanup_keeps_its_audio(monkeypatch, tmp_path):
    cleaning = Event()
    allow_cleanup = Event()

    class Provider:
        def start_stream(self, **kwargs):
            pass

        def stop_stream_cancellable(self, is_canceled):
            assert not is_canceled()
            raise TranscriptionError("finalization failed before cleanup")

        def abort_stream(self):
            pass

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *a, **k: Provider()
    )
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    last = LastRecordingStore(
        audio_path=tmp_path / "last.wav", state_path=tmp_path / "last.json"
    )
    controller, _app = make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(engine="deepgram", mode="streaming", has_deepgram_key=True)
        ),
        history_store=TranscriptHistoryStore(tmp_path / "history.json"),
        last_recording_store=last,
        unfinished_recording_store=unfinished,
    )
    release = controller._release_stream_job_runtime
    wav = b"RIFF captured synthetic audio"

    def pause_cleanup(job, **kwargs):
        if not cleaning.is_set():
            cleaning.set()
            assert allow_cleanup.wait(5)
        release(job, **kwargs)

    monkeypatch.setattr(controller, "_release_stream_job_runtime", pause_cleanup)
    try:
        controller.start_recording()
        controller._stream_connect_done.result(timeout=3)
        controller._audio_capture._wav_bytes = wav
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert cleaning.wait(3)
        controller.cancel_current_action()
        _quit_after_replacing_canceled_recording(
            controller, job, last, unfinished, expected_wav=wav
        )
    finally:
        allow_cleanup.set()
        controller.shutdown()


def test_cancel_keeps_a_failure_reported_by_a_running_local_finalizer(monkeypatch):
    reported = Event()
    return_error = Event()

    class Provider:
        def start_stream(self, *, on_error, **kwargs):
            self.on_error = on_error

        def stop_stream_cancellable(self, is_canceled):
            self.on_error("Local inference failed during Stop.")
            reported.set()
            assert return_error.wait(5)
            raise TranscriptionError("Local inference failed during Stop.")

        def abort_stream(self):
            pass

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *args, **kwargs: Provider()
    )
    controller, app = _make_streaming_controller()
    failures = []
    controller.transcription_failed.connect(
        lambda _token, error: failures.append(error)
    )
    wav = b"RIFF captured synthetic audio"
    try:
        controller.start_recording()
        controller._stream_connect_done.result(timeout=3)
        controller._audio_capture._wav_bytes = wav
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert reported.wait(3)
        controller.cancel_current_action()
        return_error.set()
        job.future.result(timeout=3)
        app.processEvents()
        assert failures == ["Local inference failed during Stop."]
        assert controller._last_failed_wav_bytes == wav
    finally:
        return_error.set()
        controller.shutdown()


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
                "_persist_last_recording_audio",
                lambda *_a: (
                    while_saving.append(provider.cancellation.requested()) or False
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


@pytest.mark.parametrize("engine", ["deepgram", "soniox", "elevenlabs"])
@pytest.mark.parametrize(
    ("ending", "outcome"),
    [
        ("cancel", "empty"),
        ("cancel", "partial"),
        ("cancel", "provider-error"),
        ("cancel", "late-sender-error"),
        ("cancel", "late-sender-error-with-partial"),
        ("cancel", "post-drain-sender-error"),
        ("cancel", "close-interrupted-write"),
        ("quit", "partial"),
        ("cancel-and-quit", "empty"),
        ("cancel-and-quit", "provider-error"),
        ("cancel-and-quit", "control-error"),
        ("cancel-and-quit", "drain-timeout"),
        ("cancel-and-quit", "post-drain-sender-error"),
        ("stop", "empty"),
    ],
)
def test_a_blocked_socket_sender_keeps_the_real_drain_outcome(
    monkeypatch, tmp_path, engine, ending, outcome
):
    entered_send = Event()
    release_send = Event()
    entered_drain = Event()
    allow_drain = Event()
    closing = Event()
    allow_close = Event()
    sent_audio = []
    controls = []
    socket = None
    late_sender_error = outcome.startswith("late-sender-error")
    post_drain_sender_error = outcome == "post-drain-sender-error"
    has_partial = outcome in {"partial", "late-sender-error-with-partial"}

    class Socket:
        def __init__(self, url, header, on_open, on_message, on_error, on_close):
            nonlocal socket
            self.first_session = socket is None
            socket = self
            self.on_open = on_open
            self.on_message = on_message
            self.on_error = on_error
            self.on_close = on_close

        def run_forever(self):
            if engine == "elevenlabs":
                self.deliver({"message_type": "session_started"})
            else:
                self.on_open(self)

        def send(self, payload, opcode=None):
            if not self.first_session:
                return
            is_audio = opcode == 2 or (
                engine == "elevenlabs" and json.loads(payload)["audio_base_64"]
            )
            if is_audio:
                sent_audio.append(payload)
            else:
                controls.append(payload)
                if outcome == "control-error" and entered_send.is_set():
                    raise OSError("connection broke sending the last control")
                return
            entered_send.set()
            assert release_send.wait(5)
            if late_sender_error or post_drain_sender_error:
                raise OSError("the socket write timed out after Cancel")
            if outcome == "close-interrupted-write":
                raise OSError("our socket close interrupted the write")

        def deliver(self, message):
            self.on_message(self, json.dumps(message))

        def close(self):
            if self.first_session and outcome == "close-interrupted-write":
                release_send.set()
                sender.join(timeout=3)
            self.on_close(self, 1000, "")

    providers = {
        "deepgram": deepgram_provider.DeepgramTranscriber,
        "soniox": SonioxTranscriber,
        "elevenlabs": ElevenLabsTranscriber,
    }
    limits = {
        "deepgram": (deepgram_provider, "_STREAM_SENDER_DRAIN_TIMEOUT_S"),
        "soniox": (soniox_stream, "_SENDER_DRAIN_TIMEOUT_S"),
        "elevenlabs": (elevenlabs_realtime, "_DRAIN_TIMEOUT_S"),
    }
    module = SimpleNamespace(WebSocketApp=Socket, ABNF=SimpleNamespace(OPCODE_BINARY=2))

    def create_provider():
        new_provider = providers[engine](api_key="synthetic")
        monkeypatch.setattr(new_provider, "_get_websocket_module", lambda: module)
        return new_provider

    provider = create_provider()
    instances = iter((provider, create_provider()))
    timeout_module, timeout_name = limits[engine]
    monkeypatch.setattr(timeout_module, timeout_name, 0.1)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: next(instances)
    )
    settings = AppSettings(
        engine=engine, mode="streaming", **{f"has_{engine}_key": True}
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    last_recording = LastRecordingStore(
        audio_path=tmp_path / "last.wav", state_path=tmp_path / "last.json"
    )
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        history_store=history,
        last_recording_store=last_recording,
        unfinished_recording_store=unfinished,
    )
    failures = []
    controller.transcription_failed.connect(
        lambda _token, error: failures.append(error)
    )
    previous_retry = b"RIFF separate failed recording"
    wav = b"RIFF captured synthetic audio"
    controller._hold_failed_audio_for_retry(previous_retry, "")
    try:
        controller.start_recording()
        controller._stream_connect_thread.join(timeout=3)
        assert socket is not None
        controls.clear()  # exclude Soniox's handshake from the Stop assertions
        if has_partial:
            partials = {
                "deepgram": {
                    "channel": {"alternatives": [{"transcript": "known text"}]}
                },
                "soniox": {"tokens": [{"text": "known text", "is_final": False}]},
                "elevenlabs": {
                    "message_type": "partial_transcript",
                    "text": "known text",
                },
            }
            socket.deliver(partials[engine])
        capture = controller._audio_capture
        capture._wav_bytes = wav
        capture.chunk_callback(b"first frame")
        assert entered_send.wait(3)
        capture.chunk_callback(b"second frame")

        if engine == "deepgram":
            drain_owner, drain_name = provider, "_drain_stream_sender"
            sender = provider._stream_send_thread
        else:
            drain_owner, drain_name = provider._stream_session, "_drain_sender"
            sender = drain_owner._sender
        drain = getattr(drain_owner, drain_name)

        def pause_drain(*args, **kwargs):
            entered_drain.set()
            assert allow_drain.wait(3)
            return drain(*args, **kwargs)

        monkeypatch.setattr(drain_owner, drain_name, pause_drain)
        if outcome in {"drain-timeout", "control-error", "post-drain-sender-error"}:
            close_name = (
                "_close_finalizing_stream_socket"
                if engine == "deepgram"
                else "_close_socket"
            )
            close = getattr(drain_owner, close_name)

            def pause_close(*args):
                closing.set()
                assert allow_close.wait(5)
                return close(*args)

            monkeypatch.setattr(drain_owner, close_name, pause_close)
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert entered_drain.wait(3)
        if outcome in {"drain-timeout", "control-error"}:
            if outcome == "control-error":
                release_send.set()
            allow_drain.set()
            assert closing.wait(3)
        if outcome == "provider-error":
            socket.on_error(socket, OSError("connection broke during Stop"))
        if ending in {"cancel", "cancel-and-quit"}:
            controller.cancel_current_action()
        if post_drain_sender_error:
            allow_drain.set()
            assert closing.wait(3)
        if late_sender_error or post_drain_sender_error:
            release_send.set()
            sender.join(timeout=3)
            assert not sender.is_alive()
        if ending == "cancel-and-quit":
            _quit_after_replacing_canceled_recording(
                controller,
                job,
                last_recording,
                unfinished,
                expected_wav=wav if outcome != "empty" else None,
            )
        elif ending == "quit":
            controller.begin_transcription_shutdown()
        allow_close.set()
        allow_drain.set()
        job.future.result(timeout=3)
        if ending in {"quit", "cancel-and-quit"}:
            controller.shutdown()
        else:
            app.processEvents()
        if outcome == "close-interrupted-write":
            assert release_send.is_set()
            assert not sender.is_alive()
        assert len(sent_audio) == (2 if outcome == "control-error" else 1)
        assert len(controls) == (1 if outcome == "control-error" else 0)
        assert controller._text_inserter.calls == []
        if has_partial:
            [entry] = history.load()
            assert entry.text == "known text"
            assert Path(entry.source_audio_path).read_bytes() == wav
            if late_sender_error:
                assert (
                    "the socket write timed out after Cancel"
                    in job.stream_incomplete_reason
                )
            else:
                assert job.stream_incomplete_reason == (
                    "Streaming stopped before queued audio could be sent."
                )
        else:
            assert history.load() == []
        if ending == "cancel" and (
            outcome == "late-sender-error" or post_drain_sender_error
        ):
            [failure] = failures
            assert "the socket write timed out after Cancel" in failure
            assert controller._last_failed_wav_bytes == wav
        elif outcome == "provider-error" and ending == "cancel":
            assert failures and all(
                "connection broke during Stop" in f for f in failures
            )
            assert controller._last_failed_wav_bytes == wav
        elif ending == "stop":
            assert failures and (
                "could not be sent" in failures[0]
                or "draining queued streaming audio" in failures[0]
            )
            assert controller._last_failed_wav_bytes == wav
        else:
            assert failures == []
            assert controller._last_failed_wav_bytes == previous_retry
    finally:
        allow_close.set()
        allow_drain.set()
        release_send.set()
        controller.shutdown()


@pytest.mark.parametrize(
    ("ending", "outcome"),
    [
        ("cancel", "empty"),
        ("cancel", "partial"),
        ("cancel", "provider-error"),
        ("quit", "partial"),
        ("cancel-and-quit", "empty"),
        ("cancel-and-quit", "provider-error"),
        ("cancel-and-quit", "early-termination"),
        ("stop", "acknowledged"),
    ],
)
def test_assemblyai_sdk_disconnect_preserves_the_real_stop_outcome(
    monkeypatch, tmp_path, ending, outcome
):
    from assemblyai.streaming.v3 import StreamingEvents
    from assemblyai.streaming.v3 import client as sdk_client
    from websockets.uri import parse_uri

    incoming = Queue()
    terminate_sent = Event()
    early_failure = Event()
    allow_notify = Event()
    partial_seen = Event()
    closing = Event()
    allow_close = Event()
    sockets = []

    class Socket:
        def __init__(self, uri, **_options):
            self.protocol = SimpleNamespace(uri=parse_uri(uri))
            sockets.append(self)

        def send(self, payload):
            if isinstance(payload, str) and json.loads(payload)["type"] == "Terminate":
                terminate_sent.set()

        def recv(self, timeout):
            try:
                return json.dumps(incoming.get(timeout=min(timeout, 0.05)))
            except Empty:
                raise TimeoutError from None

        def close(self):
            closing.set()
            # The SDK dispatches a server error before closing and setting
            # its shared Stop event. Hold that close to order Cancel in between.
            if self is sockets[0] and (
                outcome == "provider-error" or ending == "cancel-and-quit"
            ):
                assert allow_close.wait(5)

    monkeypatch.setattr(sdk_client, "websocket_connect", Socket)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    provider = AssemblyAITranscriber(api_key="synthetic")
    providers = iter((provider, AssemblyAITranscriber(api_key="synthetic")))
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: next(providers)
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    last_recording = LastRecordingStore(
        audio_path=tmp_path / "last.wav", state_path=tmp_path / "last.json"
    )
    controller, app = make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(engine="assemblyai", mode="streaming", has_assemblyai_key=True)
        ),
        history_store=history,
        unfinished_recording_store=unfinished,
        last_recording_store=last_recording,
    )
    previous_retry = b"RIFF older failed recording"
    wav = b"RIFF captured synthetic audio"
    controller._hold_failed_audio_for_retry(previous_retry, "")
    failures = []
    controller.transcription_failed.connect(
        lambda _token, error: failures.append(error)
    )
    try:
        controller.start_recording()
        controller._stream_connect_done.result(timeout=3)
        if outcome == "partial":
            provider._stream_client.on(
                StreamingEvents.Turn, lambda *_: partial_seen.set()
            )
            incoming.put(
                {
                    "type": "Turn",
                    "turn_order": 0,
                    "turn_is_formatted": False,
                    "end_of_turn": False,
                    "transcript": "known text",
                    "end_of_turn_confidence": 0.5,
                    "words": [],
                }
            )
            assert partial_seen.wait(3)
        if outcome == "early-termination":
            notify = provider._notify_stream_error

            def pause_notify(*args, **kwargs):
                early_failure.set()
                assert allow_notify.wait(5)
                return notify(*args, **kwargs)

            monkeypatch.setattr(provider, "_notify_stream_error", pause_notify)
            incoming.put({"type": "Termination"})
            assert early_failure.wait(3)
        controller._audio_capture._wav_bytes = wav
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        if outcome != "early-termination":
            assert terminate_sent.wait(3)
        if outcome == "provider-error":
            incoming.put({"type": "Error", "error": "the service rejected the stream"})
            assert closing.wait(3)
        if ending == "cancel":
            controller.cancel_current_action()
        elif ending == "cancel-and-quit":
            controller.cancel_current_action()
            if outcome != "early-termination":
                assert closing.wait(3)
            _quit_after_replacing_canceled_recording(
                controller,
                job,
                last_recording,
                unfinished,
                expected_wav=wav if outcome != "empty" else None,
            )
        elif ending == "quit":
            controller.begin_transcription_shutdown()
            controller.preserve_transcription_on_shutdown()
        else:
            incoming.put({"type": "Termination"})
        allow_notify.set()
        allow_close.set()
        job.future.result(timeout=3)
        app.processEvents()
        assert closing.wait(3)
        assert controller._text_inserter.calls == []
        if outcome == "partial":
            [entry] = history.load()
            assert entry.text == "known text"
            assert Path(entry.source_audio_path).read_bytes() == wav
            assert job.stream_incomplete_reason == (
                "Streaming stopped before queued audio could be sent."
            )
        else:
            assert history.load() == []
        if outcome == "provider-error" and ending == "cancel":
            [failure] = failures
            assert "the service rejected the stream" in failure
            assert controller._last_failed_wav_bytes == wav
        else:
            assert failures == []
            assert controller._last_failed_wav_bytes == previous_retry
    finally:
        allow_notify.set()
        allow_close.set()
        incoming.put({"type": "Termination"})
        controller.shutdown()


@pytest.mark.parametrize(
    "ending", ["cancel", "cancel-before-notification", "cancel-at-worker-start", "stop"]
)
def test_completed_handoff_retains_failure_while_finalize_is_queued(
    monkeypatch, tmp_path, ending
):
    class Socket:
        def __init__(self, _url, header, on_open, on_message, on_error, on_close):
            self.on_open = on_open
            self.on_error = on_error
            self.on_close = on_close

        def run_forever(self):
            self.on_open(self)

        def send(self, *_args, **_kwargs):
            pass

        def close(self):
            self.on_close(self, 1000, "")

    provider = deepgram_provider.DeepgramTranscriber(api_key="synthetic")
    module = SimpleNamespace(WebSocketApp=Socket, ABNF=SimpleNamespace(OPCODE_BINARY=2))
    monkeypatch.setattr(provider, "_get_websocket_module", lambda: module)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: provider
    )
    controller, app = make_controller(
        settings_store=FakeSettingsStore(
            AppSettings(engine="deepgram", mode="streaming", has_deepgram_key=True)
        ),
        unfinished_recording_store=UnfinishedRecordingStore(tmp_path / "unfinished"),
    )
    finalized = Event()
    release_executor = Event()
    worker_starting = Event()
    allow_worker_check = Event()
    stop_stream = provider.stop_stream

    def observe_stop_stream():
        finalized.set()
        return stop_stream()

    monkeypatch.setattr(provider, "stop_stream", observe_stop_stream)
    if ending == "cancel-at-worker-start":
        finalize_worker = controller._finalize_stream_worker

        def pause_worker(*args):
            worker_starting.set()
            assert allow_worker_check.wait(5)
            return finalize_worker(*args)

        monkeypatch.setattr(controller, "_finalize_stream_worker", pause_worker)
    occupied_worker = controller._stream_finalize_executor.submit(
        release_executor.wait, 8
    )
    background_failures = []
    terminal_failures = []
    controller.background_transcription_failed.connect(background_failures.append)
    controller.transcription_failed.connect(
        lambda _token, error: terminal_failures.append(error)
    )
    previous_retry = b"RIFF older failed recording"
    wav = b"RIFF captured synthetic audio"
    controller._hold_failed_audio_for_retry(previous_retry, "")
    notification_waiting = Event()
    allow_notification = Event()
    error_thread = None
    try:
        controller.start_recording()
        controller._stream_connect_done.result(timeout=3)
        assert controller._stream_preconnect_chunks is None
        socket = provider._stream_ws
        controller._audio_capture._wav_bytes = wav
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert not job.future.running()
        error = OSError("the network failed after the handoff")
        if ending in {"cancel-before-notification", "cancel-at-worker-start"}:
            notify = provider._notify_stream_error

            def pause_notification(*args, **kwargs):
                notification_waiting.set()
                assert allow_notification.wait(5)
                return notify(*args, **kwargs)

            monkeypatch.setattr(provider, "_notify_stream_error", pause_notification)
            error_thread = Thread(target=socket.on_error, args=(socket, error))
            error_thread.start()
            assert notification_waiting.wait(3)
            assert job.stream_audio_cancellation.provider_failed_before_cancel()
        else:
            socket.on_error(socket, error)
        app.processEvents()
        assert background_failures == terminal_failures == []
        if ending != "stop":
            if ending == "cancel-at-worker-start":
                release_executor.set()
                assert worker_starting.wait(3)
            controller.cancel_current_action()
            if ending == "cancel-at-worker-start":
                assert not job.future.cancelled()
                allow_worker_check.set()
                job.future.result(timeout=3)
            else:
                assert job.future.cancelled()
            assert not finalized.is_set()
            if error_thread is not None:
                allow_notification.set()
                error_thread.join(timeout=3)
                assert not error_thread.is_alive()
                app.processEvents()
        else:
            release_executor.set()
            job.future.result(timeout=3)
            app.processEvents()
            assert finalized.is_set()
        assert controller._last_failed_wav_bytes == wav
        assert controller._older_failed_audio == [(previous_retry, "")]
        expected = (
            "The speech service failed before the stream was canceled."
            if error_thread is not None
            else str(error)
        )
        if ending == "cancel-at-worker-start":
            # One terminal signal leads to one background notification.
            assert terminal_failures == [expected]
            [failure] = background_failures
        else:
            [failure] = background_failures + terminal_failures
        assert expected in failure
    finally:
        allow_notification.set()
        allow_worker_check.set()
        if error_thread is not None:
            error_thread.join(timeout=3)
        release_executor.set()
        occupied_worker.result(timeout=3)
        controller.shutdown()


@pytest.mark.parametrize(
    "outcome",
    [
        "queue push times out",
        "connect join times out",
        "provider failure",
        "provider failure at join timeout",
        "queued failure",
    ],
)
def test_cancel_preserves_retry_after_an_interrupted_preconnect_flush(
    monkeypatch, outcome
):
    entered_connect = Event()
    allow_connect = Event()
    entered_push = Event()
    release_push = Event()
    entered_join = Event()
    allow_join = Event()
    release_executor = Event()
    aborted = Event()

    class Provider:
        def start_stream(self, *, on_partial, on_error):
            self.on_error = on_error
            entered_connect.set()
            assert allow_connect.wait(3)

        def push_audio_chunk(self, chunk, *, block_timeout_s=None):
            assert block_timeout_s is not None
            entered_push.set()
            assert release_push.wait(5)
            raise TranscriptionError(
                "The audio queue could not take the data."
            ) from Full()

        def abort_stream(self):
            aborted.set()

    provider = Provider()
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: provider
    )
    monkeypatch.setattr("stt_app.controller.STREAMING_CONNECT_JOIN_TIMEOUT_S", 0.1)
    controller, app = _make_streaming_controller()
    failures = []
    controller.background_transcription_failed.connect(failures.append)
    previous_retry = b"RIFF separate failed recording"
    controller._hold_failed_audio_for_retry(previous_retry, "")
    original_await = controller._await_stream_connect

    def pause_connect_join(job):
        entered_join.set()
        assert allow_join.wait(3)
        return original_await(job)

    monkeypatch.setattr(controller, "_await_stream_connect", pause_connect_join)
    connect_thread = None
    queued = outcome == "queued failure"
    provider_failed = outcome in (
        "provider failure",
        "provider failure at join timeout",
        "queued failure",
    )
    join_times_out = outcome in (
        "connect join times out",
        "provider failure at join timeout",
    )
    executor_task = None
    try:
        if queued:
            executor_task = controller._stream_finalize_executor_for(
                controller.settings
            ).submit(release_executor.wait, 8)
        controller.start_recording()
        connect_thread = controller._stream_connect_thread
        assert entered_connect.wait(3)
        captured = b"RIFF captured synthetic audio"
        controller._audio_capture._wav_bytes = captured
        controller._audio_capture.chunk_callback(b"buffered frame")
        allow_connect.set()
        assert entered_push.wait(3)
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        if not queued:
            assert entered_join.wait(3)
        if provider_failed:
            provider.on_error("The connection broke during the buffered audio flush.")
            app.processEvents()
            assert failures == []  # the finalizer owns the result now
        controller.cancel_current_action()
        if not join_times_out:
            release_push.set()
            connect_thread.join(timeout=3)
            assert not connect_thread.is_alive()
        allow_join.set()
        if queued:
            assert job.future.cancelled()
        else:
            job.future.result(timeout=3)
        app.processEvents()
        if provider_failed:
            [failure] = failures
            assert "The connection broke during the buffered audio flush." in failure
            assert controller._last_failed_wav_bytes == captured
        else:
            assert failures == []
            assert controller._last_failed_wav_bytes == previous_retry
    finally:
        allow_connect.set()
        allow_join.set()
        release_executor.set()
        release_push.set()
        if executor_task is not None:
            executor_task.result(timeout=3)
        if connect_thread is not None:
            connect_thread.join(timeout=3)
        controller.shutdown()
    assert aborted.is_set()


@pytest.mark.parametrize(
    ("failure_stage", "join_times_out"),
    [
        pytest.param("join", False, id="write-failure-before-join-returns"),
        pytest.param("join", True, id="write-failure-before-join-timeout"),
        pytest.param("abort", False, id="write-failure-before-abort-close"),
        pytest.param("close", False, id="write-interrupted-by-abort"),
    ],
)
def test_cancel_during_preconnect_join_keeps_a_real_socket_write_failure(
    monkeypatch, failure_stage, join_times_out
):
    allow_open = Event()
    sending = Event()
    release_send = Event()
    closing = Event()
    release_handoff = Event()
    joining = Event()
    allow_join = Event()
    aborting = Event()
    allow_abort = Event()
    sent = []

    class Socket:
        def __init__(self, url, header, on_open, on_message, on_error, on_close):
            self.on_open = on_open
            self.on_close = on_close

        def run_forever(self):
            assert allow_open.wait(5)
            self.on_open(self)

        def send(self, payload, opcode=None):
            sent.append((payload, opcode))
            if opcode == 2:
                sending.set()
                assert release_send.wait(5)
                if closing.is_set():
                    raise OSError("our socket close interrupted the write")
                raise OSError("the network failed independently of close")

        def close(self):
            closing.set()
            release_send.set()
            self.on_close(self, 1000, "")

    provider = deepgram_provider.DeepgramTranscriber(api_key="synthetic")
    module = SimpleNamespace(WebSocketApp=Socket, ABNF=SimpleNamespace(OPCODE_BINARY=2))
    monkeypatch.setattr(provider, "_get_websocket_module", lambda: module)
    push = provider.push_audio_chunk

    def pause_handoff(chunk, *, block_timeout_s=None):
        assert block_timeout_s is not None
        push(chunk, block_timeout_s=block_timeout_s)
        assert release_handoff.wait(5)

    monkeypatch.setattr(provider, "push_audio_chunk", pause_handoff)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: provider
    )
    monkeypatch.setattr("stt_app.controller.STREAMING_CONNECT_JOIN_TIMEOUT_S", 0.1)
    settings = AppSettings(engine="deepgram", mode="streaming", has_deepgram_key=True)
    controller, app = make_controller(settings_store=FakeSettingsStore(settings))
    await_connect = controller._await_stream_connect
    abort_stream = provider.abort_stream

    def pause_join(job):
        joining.set()
        assert allow_join.wait(5)
        return await_connect(job)

    def pause_abort():
        aborting.set()
        assert allow_abort.wait(5)
        abort_stream()

    monkeypatch.setattr(controller, "_await_stream_connect", pause_join)
    if failure_stage == "abort":
        monkeypatch.setattr(provider, "abort_stream", pause_abort)
    failures = []
    controller.background_transcription_failed.connect(failures.append)
    previous_retry = b"RIFF older failed recording"
    wav = b"RIFF captured synthetic audio"
    controller._hold_failed_audio_for_retry(previous_retry, "")
    connect_thread = None
    try:
        controller.start_recording()
        connect_thread = controller._stream_connect_thread
        capture = controller._audio_capture
        capture._wav_bytes = wav
        capture.chunk_callback(b"buffered audio")
        allow_open.set()
        assert sending.wait(3)
        sender = provider._stream_send_thread
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert joining.wait(3)
        controller.cancel_current_action()
        cancellation = job.stream_audio_cancellation
        assert cancellation.requested()
        assert not cancellation.provider_failed_before_cancel()
        assert not cancellation.socket_write_failed()
        if failure_stage == "abort":
            release_handoff.set()
            job.connect_done.result(timeout=3)
            allow_join.set()
            assert aborting.wait(3)
        if failure_stage != "close":
            release_send.set()
            sender.join(timeout=3)
            assert not sender.is_alive()
            assert not closing.is_set()
            assert cancellation.socket_write_failed()
        if not join_times_out:
            release_handoff.set()
            job.connect_done.result(timeout=3)
        allow_join.set()
        allow_abort.set()
        job.future.result(timeout=3)
        if join_times_out:
            assert connect_thread.is_alive()
        assert closing.is_set()
        sender.join(timeout=3)
        assert not sender.is_alive()
        assert sent == [(b"buffered audio", 2)]
        app.processEvents()
        if failure_stage != "close":
            [failure] = failures
            assert "failed while sending audio" in failure
            assert controller._last_failed_wav_bytes == wav
        else:
            assert not cancellation.socket_write_failed()
            assert failures == []
            assert controller._last_failed_wav_bytes == previous_retry
    finally:
        allow_open.set()
        release_handoff.set()
        allow_join.set()
        allow_abort.set()
        release_send.set()
        if connect_thread is not None:
            connect_thread.join(timeout=3)
        controller.shutdown()


@pytest.mark.parametrize(
    "ending", ["cancel running", "cancel queued", "quit after cancel"]
)
def test_canceled_finalize_keeps_the_wav_linked_to_its_stashed_partial(
    monkeypatch, tmp_path, ending
):
    entered_finalize = Event()
    release_finalize = Event()

    class Provider:
        def start_stream(self, *, on_partial, on_error):
            on_partial("known incomplete text")

        def stop_stream(self):
            entered_finalize.set()
            assert release_finalize.wait(5)
            raise TranscriptionCanceled()

        def abort_stream(self):
            pass

    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: Provider()
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    last_recording = LastRecordingStore(
        audio_path=tmp_path / "last.wav", state_path=tmp_path / "last.json"
    )
    settings = AppSettings(engine="deepgram", mode="streaming", has_deepgram_key=True)
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        history_store=history,
        unfinished_recording_store=unfinished,
        last_recording_store=last_recording,
    )
    captured = b"RIFF captured synthetic audio"
    previous_retry = b"RIFF separate failed recording"
    controller._hold_failed_audio_for_retry(previous_retry, "")
    paused_worker = None
    try:
        if ending == "cancel queued":
            paused_worker = controller._stream_finalize_executor.submit(
                release_finalize.wait, 5
            )
        controller.start_recording()
        controller._stream_connect_done.result(timeout=3)
        controller._audio_capture._wav_bytes = captured
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        # Represent the slot moving on without an archive. The recording is
        # now held by the request and its previously secured recovery copy.
        controller._secure_recordings_without_transcript()
        assert unfinished.find(job.source_recording_id) is not None
        if ending != "cancel queued":
            assert entered_finalize.wait(3)
        controller.cancel_current_action()
        if ending == "quit after cancel":
            # Match the app's aboutToQuit order while the worker is still blocked.
            controller.begin_transcription_shutdown()
            controller.preserve_transcription_on_shutdown()
            assert not job.future.done()
        elif ending == "cancel running":
            release_finalize.set()
            job.future.result(timeout=3)
            app.processEvents()
        else:
            assert job.future.cancelled()

        [entry] = history.load()
        assert entry.text == "known incomplete text"
        assert entry.source_audio_path
        assert Path(entry.source_audio_path).read_bytes() == captured
        assert controller._last_failed_wav_bytes == previous_retry
    finally:
        release_finalize.set()
        if paused_worker is not None:
            paused_worker.result(timeout=3)
        controller.shutdown()
