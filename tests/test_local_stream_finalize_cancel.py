"""Cancel local streaming with native inference still in flight."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest
from conftest import FakeCapture, FakeSettingsStore, FakeTextInserter, make_controller
from test_local_nemotron import _FakeGenerator, _FakeRuntime, _transcriber
from test_transcriber import Segment, _build_pcm16_chunk

from stt_app.config import FALLBACK_HOTKEY, NEMOTRON_LANGUAGE_IDS, NEMOTRON_MODEL_SIZE
from stt_app.settings_store import AppSettings
from stt_app.transcriber import local_faster_whisper, local_nemotron
from stt_app.transcriber.local_faster_whisper import LocalFasterWhisperTranscriber
from stt_app.transcript_history import TranscriptHistoryStore


@pytest.mark.parametrize(
    ("engine", "phase"),
    [
        ("whisper", "running"),
        ("whisper", "queued"),
        ("nemotron-chunks", "running"),
        ("nemotron-chunks", "queued"),
        ("nemotron-tokens", "running"),
        ("nemotron-tokens", "queued"),
        ("nemotron-tokens", "live"),
    ],
)
def test_cancel_local_stream_releases_the_next_job(
    monkeypatch, tmp_path, engine, phase
):
    queued = phase == "queued"
    entered = Event()
    release = Event()
    stopping = Event()
    native_calls = []
    if engine == "whisper":
        languages = []

        class Model:
            def transcribe(self, _audio, *, language, **_kwargs):
                languages.append(language)

                def segments():
                    for part in (1, 2, 3):
                        native_calls.append(part)
                        if len(native_calls) == 1:
                            entered.set()
                            assert release.wait(5)
                        yield Segment(f"word{part}")

                return segments(), None

        transcriber = LocalFasterWhisperTranscriber(
            model_size="small",
            language_mode="de",
            model_factory=lambda *_args, **_kwargs: Model(),
            silence_gate_enabled=False,
            stream_partial_interval_s=0.0,
            stream_partial_min_audio_s=0.01 if queued else 10.0,
            stream_final_full_pass=True,
        )
        stream_module = local_faster_whisper
        chunk = _build_pcm16_chunk()
        settings_model = "small"
    else:
        runtime = _FakeRuntime()

        class Generator(_FakeGenerator):
            def set_inputs(self, token):
                super().set_inputs(token)
                self.pending = 2 if engine == "nemotron-tokens" else 1

            def generate_next_token(self):
                native_calls.append(self.token)
                if len(native_calls) == 1:
                    entered.set()
                    assert release.wait(5)
                self.pending -= 1
                self.done = self.pending == 0

        def generator(_model, _params):
            current = Generator()
            runtime.generators.append(current)
            return current

        monkeypatch.setattr(runtime, "Generator", generator)
        transcriber = _transcriber(monkeypatch, tmp_path, runtime, language_mode="de")
        stream_module = local_nemotron
        # All three chunks arrive in a single queue item, so a cancellation
        # check only around queue reads would decode chunks two and three.
        chunk = b"\x01\x00" * (8_960 * 3)
        settings_model = NEMOTRON_MODEL_SIZE

    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        mode="streaming",
        model_size=settings_model,
        language_mode="de",
        silence_gate_enabled=False,
    )
    inserter = FakeTextInserter()
    history = TranscriptHistoryStore(tmp_path / "history.json")
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        text_inserter=inserter,
        history_store=history,
    )
    executor = controller._executor
    assert isinstance(executor, ThreadPoolExecutor)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_args, **_kw: transcriber
    )
    monkeypatch.setattr("stt_app.controller.STREAMING_LIVE_INSERT_ENABLED", False)
    canceled = []
    failed = []
    controller.transcription_canceled.connect(canceled.append)
    controller.transcription_failed.connect(
        lambda _token, message: failed.append(message)
    )

    def start_stream_and_send(pcm):
        controller.start_recording()
        thread = controller._stream_connect_thread
        assert thread is not None
        thread.join(timeout=3)
        assert not thread.is_alive()
        app.processEvents()
        assert controller._audio_capture is not None
        assert controller._audio_capture.chunk_callback is not None
        controller._audio_capture.chunk_callback(pcm)

    release_executor = Event()
    executor_entered = Event()

    def hold_executor():
        executor_entered.set()
        assert release_executor.wait(5)

    try:
        if queued:
            executor.submit(hold_executor)
            assert executor_entered.wait(3)
        start_stream_and_send(chunk)
        stream = (
            transcriber._stream_session
            if engine == "whisper"
            else transcriber._stream_run
        )
        assert stream is not None
        stream_thread = transcriber._stream_thread
        put = stream.audio_queue.put

        def watch_stop(item):
            put(item)
            if item is stream_module._STREAM_SENTINEL:
                stopping.set()

        monkeypatch.setattr(stream.audio_queue, "put", watch_stop)
        controller._on_transcription_partial("Bereits transkribierter Text")
        token = None
        job = None
        if phase != "live":
            controller.stop_recording()
            token = controller._active_request_token
            job = controller._jobs[token]
            if queued:
                assert not job.future.running()
            else:
                assert stopping.wait(3), "finalize did not enter stop_stream"
        assert entered.wait(3), "the native decoder did not start"

        controller.cancel_current_action()
        assert controller._active_request_token is None
        if queued:
            assert job.future.cancelled()
        elif job is not None:
            assert job.runtime_lease is not None
        assert controller._transcriber_runtime_lock.locked()
        next_job = None
        if phase != "live":
            next_job = executor.submit(lambda: tuple(native_calls))
            assert not next_job.done(), "the executor is still busy"
        release.set()
        release_executor.set()

        if job is not None and not queued:
            job.future.result(timeout=3)
        stream_thread.join(timeout=3)
        assert not stream_thread.is_alive()
        if next_job is not None:
            assert next_job.result(timeout=3) == (1,)
        assert native_calls == [1]
        app.processEvents()
        expected_canceled = [token] if phase == "running" else []
        assert canceled == expected_canceled
        assert failed == []
        assert not controller._transcriber_runtime_lock.locked()
        assert [entry.text for entry in history.load()] == [
            "Bereits transkribierter Text"
        ]
        assert inserter.calls == []

        controller._settings = replace(controller._settings, language_mode="en")
        if engine == "whisper":
            transcriber.stream_partial_min_audio_s = 10.0
        start_stream_and_send(chunk)
        controller.stop_recording()
        controller._jobs[controller._active_request_token].future.result(timeout=3)
        app.processEvents()
        assert canceled == expected_canceled
        assert failed == []
        assert len(history.load()) == 2
        if engine == "whisper":
            assert languages == ["de", "en"]
        else:
            assert [g.runtime_options["lang_id"] for g in runtime.generators] == [
                str(NEMOTRON_LANGUAGE_IDS["de"]),
                str(NEMOTRON_LANGUAGE_IDS["en"]),
            ]
    finally:
        release.set()
        release_executor.set()
        controller.shutdown()
        executor.shutdown(wait=True, cancel_futures=True)
