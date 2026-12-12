import logging
import threading
import time
import warnings
import wave
from io import BytesIO

import numpy as np
import pytest
import sounddevice as sd

from stt_app import audio_capture as audio_capture_module
from stt_app import audio_devices
from stt_app.audio_capture import (
    AudioCapture,
    AudioCaptureError,
    WarmMicrophoneStream,
)
from stt_app.audio_devices import (
    SYSTEM_DEFAULT_INPUT_DEVICE,
    InputDeviceNotFoundError,
)
from stt_app.config import AUDIO_INPUT_BUFFER_S, AUDIO_NO_SIGNAL_LEVEL
from stt_app.vad import EnergyVad, VadDecision


def _wait_until(condition, timeout=2.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class FakeInputStream:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.started = False
        self.closed = False
        FakeInputStream.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


class FakeVad:
    def __init__(self, decision):
        self._decision = decision
        self.reset_called = False

    def reset(self):
        self.reset_called = True

    def process_chunk(self, chunk):
        return self._decision


def test_to_wav_bytes_has_expected_header():
    capture = AudioCapture(sample_rate=16000, channels=1)
    audio = np.ones(160, dtype=np.float32) * 0.1

    wav_bytes = capture._to_wav_bytes(audio)

    with wave.open(BytesIO(wav_bytes), "rb") as wav_file:
        assert wav_file.getframerate() == 16000
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2


def test_stop_returns_empty_bytes_without_chunks():
    capture = AudioCapture()

    wav_bytes = capture.stop()

    assert wav_bytes == b""


def test_auto_stop_callback_runs_once_when_vad_requests_stop():
    event = threading.Event()
    call_count = {"count": 0}

    def callback():
        call_count["count"] += 1
        event.set()

    vad = FakeVad(VadDecision(should_stop=True))
    capture = AudioCapture(vad=vad, auto_stop_callback=callback)

    chunk = np.ones((160, 1), dtype=np.float32) * 0.1
    capture._on_audio(chunk, 160, None, None)
    capture._on_audio(chunk, 160, None, None)

    assert event.wait(timeout=1.0)
    assert call_count["count"] == 1


def test_capture_attaches_to_running_warm_stream(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    assert len(FakeInputStream.instances) == 1

    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()

    # No second device stream is opened; audio flows via the warm dispatch.
    assert len(FakeInputStream.instances) == 1
    assert capture.is_recording is True
    chunk = np.ones((160, 1), dtype=np.float32) * 0.25
    FakeInputStream.instances[0].kwargs["callback"](chunk, 160, None, None)
    wav_bytes = capture.stop()
    assert wav_bytes
    # The warm stream keeps running for the next recording.
    assert warm.is_running is True
    # After detaching, further audio is discarded instead of recorded.
    recorded_chunks = len(capture._chunks)
    FakeInputStream.instances[0].kwargs["callback"](chunk, 160, None, None)
    assert len(capture._chunks) == recorded_chunks
    warm.close()
    assert FakeInputStream.instances[0].closed is True


def test_capture_falls_back_to_cold_stream_when_warm_not_running(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)

    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()

    # The warm stream was never started, so the capture opens its own stream.
    assert len(FakeInputStream.instances) == 1
    assert FakeInputStream.instances[0].started is True
    capture.stop()
    assert FakeInputStream.instances[0].closed is True


def test_warm_stream_allows_single_consumer(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started()

    assert warm.attach(lambda *a: None, SYSTEM_DEFAULT_INPUT_DEVICE) is True
    assert warm.attach(lambda *a: None, SYSTEM_DEFAULT_INPUT_DEVICE) is False
    warm.close()


def test_chunk_callback_receives_pcm16_bytes():
    received = {"payload": b""}

    def on_chunk(payload: bytes) -> None:
        received["payload"] = payload

    capture = AudioCapture(chunk_callback=on_chunk)
    chunk = np.array([[0.5], [-0.5], [0.0]], dtype=np.float32)

    capture._on_audio(chunk, 3, None, None)

    payload = received["payload"]
    assert isinstance(payload, bytes)
    assert len(payload) == 6  # 3 samples * int16


def test_capture_tracks_received_callback_state():
    capture = AudioCapture()
    chunk = np.ones((160, 1), dtype=np.float32) * 0.1

    assert capture.callback_count == 0
    assert capture.has_received_audio is False

    capture._on_audio(chunk, 160, None, None)

    assert capture.callback_count == 1
    assert capture.has_received_audio is True


def test_cold_stream_close_runs_even_when_stop_fails(monkeypatch):
    class StopFailingStream(FakeInputStream):
        def stop(self):
            raise RuntimeError("stop failed")

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", StopFailingStream)
    FakeInputStream.instances = []
    capture = AudioCapture()
    capture.start()
    stream = FakeInputStream.instances[0]

    capture.stop()

    assert stream.closed is True


def test_warm_start_failure_closes_partially_opened_stream(monkeypatch):
    class StartFailingStream(FakeInputStream):
        def start(self):
            raise RuntimeError("start failed")

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", StartFailingStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream()

    assert warm.ensure_started() is False

    assert FakeInputStream.instances[0].closed is True


def test_attach_does_not_block_while_warm_stream_is_starting(monkeypatch):
    start_entered = threading.Event()
    allow_start = threading.Event()

    class BlockingStartStream(FakeInputStream):
        def start(self):
            start_entered.set()
            assert allow_start.wait(timeout=1.0)
            super().start()

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", BlockingStartStream)
    warm = WarmMicrophoneStream()
    starter = threading.Thread(target=warm.ensure_started)
    starter.start()
    assert start_entered.wait(timeout=1.0)

    started = time.perf_counter()
    attached = warm.attach(lambda *_args: None, SYSTEM_DEFAULT_INPUT_DEVICE)
    elapsed = time.perf_counter() - started

    assert attached is False
    assert elapsed < 0.1
    allow_start.set()
    starter.join(timeout=1.0)
    warm.close()


def test_warm_attach_requires_matching_device_key(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(
        sample_rate=16000,
        channels=1,
        device_provider=lambda: ("mic-a", 3),
    )
    assert warm.ensure_started() is True
    assert warm.opened_device_key == "mic-a"
    assert FakeInputStream.instances[0].kwargs["device"] == 3

    capture = AudioCapture(
        sample_rate=16000,
        channels=1,
        warm_stream=warm,
        device_key="mic-b",
        device_resolver=lambda: 7,
    )
    capture.start()

    # The warm stream serves a different device, so the capture opened its
    # own cold stream on the selected one instead of attaching.
    assert capture.uses_warm_stream is False
    assert len(FakeInputStream.instances) == 2
    assert FakeInputStream.instances[1].kwargs["device"] == 7
    capture.stop()
    warm.close()


def test_an_inactive_warm_stream_falls_back_to_cold_and_restarts_after_stop(
    monkeypatch,
):
    class Stream(FakeInputStream):
        @property
        def active(self):
            return self.started

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", Stream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream()
    assert warm.ensure_started()
    stale = FakeInputStream.instances[0]
    stale.started = False
    capture = AudioCapture(warm_stream=warm)

    try:
        capture.start()
        assert not capture.uses_warm_stream
        assert len(FakeInputStream.instances) == 2
        cold = FakeInputStream.instances[1]
        cold.kwargs["callback"](_block(), 1600, None, None)

        assert _wav_frames(capture.stop(drain=False)) == 1600
        assert cold.closed
        assert _wait_until(lambda: warm.stream_is_active() is True)
        assert stale.closed
        assert len(FakeInputStream.instances) == 3
    finally:
        capture.stop(drain=False)
        warm.close()


def test_a_successful_cold_stop_retries_a_failed_dead_stream_reopen(monkeypatch):
    class Stream(FakeInputStream):
        @property
        def active(self):
            return self.started

    opens = []

    def open_stream(**kwargs):
        opens.append(kwargs)
        if len(opens) == 3:
            raise RuntimeError("device temporarily unavailable during warm reopen")
        return Stream(**kwargs)

    FakeInputStream.instances = []
    warm = WarmMicrophoneStream()
    monkeypatch.setattr(warm, "_spawn", lambda target, _name: target())
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", open_stream)

    try:
        assert warm.ensure_started()
        FakeInputStream.instances[0].started = False
        first_capture = AudioCapture(warm_stream=warm)
        first_capture.start()
        first_capture.stop(drain=False)
        assert len(opens) == 3
        assert not warm.is_running

        second_capture = AudioCapture(warm_stream=warm)
        second_capture.start()
        assert not second_capture.uses_warm_stream
        second_capture.stop(drain=False)
        assert len(opens) == 5
        assert warm.stream_is_active() is True
    finally:
        warm.close()


def test_a_default_change_invalidates_an_open_already_in_flight(monkeypatch):
    warm = WarmMicrophoneStream()
    FakeInputStream.instances = []

    def open_stream(**kwargs):
        if not FakeInputStream.instances:
            # The default changes after the open began, before it publishes.
            warm.invalidate_default_device()
        return FakeInputStream(**kwargs)

    def consumer(*_args):
        pass

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", open_stream)
    try:
        assert warm.ensure_started()
        assert not warm.attach(consumer, SYSTEM_DEFAULT_INPUT_DEVICE)
        assert warm.close_if_idle()
        assert warm.ensure_started()
        assert warm.attach(consumer, SYSTEM_DEFAULT_INPUT_DEVICE)
    finally:
        warm.close()


def test_cold_open_with_missing_selected_device_raises(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []

    def _resolver():
        raise InputDeviceNotFoundError("Gone Mic")

    capture = AudioCapture(device_key="Gone Mic", device_resolver=_resolver)

    with pytest.raises(AudioCaptureError) as excinfo:
        capture.start()

    assert "Gone Mic" in str(excinfo.value)
    assert "not connected" in str(excinfo.value)
    assert capture.is_recording is False
    assert FakeInputStream.instances == []


def test_warm_restart_is_deferred_while_a_recording_is_attached(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()
    assert capture.uses_warm_stream is True

    warm.request_restart()

    # Still the original stream: the restart must not cut off the recording.
    assert len(FakeInputStream.instances) == 1
    assert FakeInputStream.instances[0].closed is False
    chunk = np.ones((160, 1), dtype=np.float32) * 0.25
    FakeInputStream.instances[0].kwargs["callback"](chunk, 160, None, None)
    assert len(capture._chunks) == 1

    capture.stop()
    # Detach executes the deferred restart on a worker thread.
    assert _wait_until(
        lambda: (
            len(FakeInputStream.instances) == 2
            and FakeInputStream.instances[0].closed
            and FakeInputStream.instances[1].started
        )
    )
    assert warm.is_running is True
    warm.close()


def test_warm_request_close_is_deferred_until_detach(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()

    warm.request_close()

    # The recording keeps its audio source until it stops.
    assert FakeInputStream.instances[0].closed is False
    chunk = np.ones((160, 1), dtype=np.float32) * 0.25
    FakeInputStream.instances[0].kwargs["callback"](chunk, 160, None, None)
    assert len(capture._chunks) == 1
    # A pending close also refuses new consumers.
    assert warm.attach(lambda *a: None, SYSTEM_DEFAULT_INPUT_DEVICE) is False

    capture.stop()
    assert _wait_until(lambda: FakeInputStream.instances[0].closed)
    assert warm.is_running is False


def test_warm_request_close_without_consumer_closes(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True

    warm.request_close()

    assert _wait_until(lambda: FakeInputStream.instances[0].closed)
    assert warm.is_running is False


def test_warm_restart_reresolves_the_device(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    device = {"key": "mic-a", "index": 1}
    warm = WarmMicrophoneStream(
        sample_rate=16000,
        channels=1,
        device_provider=lambda: (device["key"], device["index"]),
    )
    assert warm.ensure_started() is True
    assert FakeInputStream.instances[0].kwargs["device"] == 1

    device["key"] = "mic-b"
    device["index"] = 5
    warm.request_restart()

    assert _wait_until(
        lambda: (
            len(FakeInputStream.instances) == 2
            and FakeInputStream.instances[0].closed
            and warm.opened_device_key == "mic-b"
        )
    )
    assert FakeInputStream.instances[1].kwargs["device"] == 5
    warm.close()


def test_warm_close_if_idle_refuses_while_attached(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()

    assert warm.close_if_idle() is False
    assert FakeInputStream.instances[0].closed is False

    capture.stop()
    assert warm.close_if_idle() is True
    assert FakeInputStream.instances[0].closed is True
    assert warm.is_running is False


class _BlockingStartStream:
    """An open that is slow to start, which is the case the warm stream exists for."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.started = threading.Event()
        self.release = threading.Event()

    def start(self):
        self.started.set()
        assert self.release.wait(timeout=5), "the test never released the open"

    def stop(self):
        pass

    def close(self):
        self.closed = True


def test_attach_itself_refuses_a_stream_open_on_another_device(monkeypatch):
    """The invariant belongs to `attach`, not to the caller that used to check.

    "Never silently record from another device" is the rule the whole
    device-resolution path exists for, and `AudioCapture.start` used to read
    `opened_device_key` and then call `attach` -- two acquisitions of the same
    lock with a gap between them. Nothing was observed going through that gap,
    but an invariant documented as belonging to a function that does not hold
    it is the shape a later refactor drops.
    """
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(
        sample_rate=16000,
        channels=1,
        device_provider=lambda: ("mic-a", 3),
    )
    assert warm.ensure_started() is True
    assert warm.opened_device_key == "mic-a"

    assert warm.attach(lambda *a: None, "mic-b") is False
    assert warm.attach(lambda *a: None, SYSTEM_DEFAULT_INPUT_DEVICE) is False
    assert warm.attach(lambda *a: None, "mic-a") is True
    warm.close()


class _BlockingCloseStream:
    """A close that takes a while, which a locked-down audio stack does."""

    instances: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closing = threading.Event()
        self.release = threading.Event()
        self.closed = False
        _BlockingCloseStream.instances.append(self)

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        self.closing.set()
        assert self.release.wait(timeout=5), "the test never released the close"
        self.closed = True


def _warm_with_blocking_close(monkeypatch):
    _BlockingCloseStream.instances = []
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _BlockingCloseStream)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    return warm


def test_warm_close_if_idle_waits_for_an_open_in_flight_and_then_closes_it(
    monkeypatch,
):
    """It must not report the registry clear while an open is in flight.

    The open holds `portaudio_guard()` across construct/start/register, so a
    refresh begun on the strength of a True blocks on that lock, then finds
    the stream registered while it waited and refuses -- and the caller only
    retries a refused refresh on the next recording stop or abort, so a
    hot-plugged microphone stays invisible until the user records once.
    Answering False instead (the first fix) left the same refresh deferred to
    the same moment; waiting for the open and closing its stream is what lets
    the re-enumeration run now.
    """
    opened: list[_BlockingStartStream] = []

    def _factory(**kwargs):
        stream = _BlockingStartStream(**kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    live_before = audio_devices.live_stream_count()
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    opener = threading.Thread(target=warm.ensure_started, daemon=True)
    opener.start()
    answers = _answers_with_registry(warm)
    closer = threading.Thread(target=answers.run, daemon=True)
    try:
        assert _wait_until(lambda: opened and opened[0].started.is_set())
        closer.start()
        time.sleep(0.2)
        assert closer.is_alive(), "it answered while the open was still in flight"
        assert answers.seen == []
    finally:
        for stream in opened:
            stream.release.set()
        opener.join(timeout=5)
        closer.join(timeout=5)

    # The registry is what the caller acts on, at the moment of the answer.
    assert answers.seen == [(True, live_before)]
    assert opened[0].closed is True
    assert warm.is_running is False
    assert audio_devices.live_stream_count() == live_before


def test_warm_close_if_idle_waits_for_a_close_a_restart_handed_to_a_helper(
    monkeypatch,
):
    """A stream a helper is still closing is still open and still registered.

    `request_restart` nulls `_stream` and closes on a helper thread, so
    `close_if_idle` answered True while that close was running,
    `try_refresh_input_devices` found the stream registered and refused, and
    the refresh was deferred to the next recording stop. Reached every time a
    recording stop runs `detach` (a deferred restart) and then arms exactly
    this refresh.
    """
    live_before = audio_devices.live_stream_count()
    warm = _warm_with_blocking_close(monkeypatch)
    warm.request_restart()
    first = _BlockingCloseStream.instances[0]
    assert _wait_until(first.closing.is_set)
    answers = _answers_with_registry(warm)
    closer = threading.Thread(target=answers.run, daemon=True)
    closer.start()
    time.sleep(0.2)
    try:
        assert closer.is_alive(), "it answered while the helper was still closing"
        assert audio_devices.live_stream_count() == live_before + 1
    finally:
        first.release.set()
        closer.join(timeout=5)

    assert answers.seen == [(True, live_before)]
    # The helper's reopen was superseded by the close: nothing runs behind
    # the caller's back while it re-enumerates.
    time.sleep(0.2)
    assert len(_BlockingCloseStream.instances) == 1
    assert warm.is_running is False


class _answers_with_registry:
    """`close_if_idle`'s answer paired with the registry at that instant.

    The caller reads True as "the registry is clear" and re-enumerates on the
    spot, so a count taken after joining the other threads proves nothing
    about what the caller saw.
    """

    def __init__(self, warm):
        self._warm = warm
        self.seen: list[tuple[bool, int]] = []

    def run(self):
        answer = self._warm.close_if_idle()
        self.seen.append((answer, audio_devices.live_stream_count()))


class _BlockingStartAndCloseStream:
    """Slow to start *and* slow to close: the superseded-open case needs both."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.started = threading.Event()
        self.release_start = threading.Event()
        self.closing = threading.Event()
        self.release_close = threading.Event()

    def start(self):
        self.started.set()
        assert self.release_start.wait(timeout=5), "the test never released the open"

    def stop(self):
        pass

    def close(self):
        self.closing.set()
        assert self.release_close.wait(timeout=5), "the test never released the close"
        self.closed = True


def _superseded_open(monkeypatch):
    opened: list[_BlockingStartAndCloseStream] = []

    def _factory(**kwargs):
        stream = _BlockingStartAndCloseStream(**kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    opener = threading.Thread(target=warm.ensure_started, daemon=True)
    opener.start()
    assert _wait_until(lambda: opened and opened[0].started.is_set())
    return warm, opened, opener


def test_warm_close_if_idle_closes_a_superseded_open_before_it_answers(
    monkeypatch,
):
    """The open that `close_if_idle` waits for produces a stream *it* must
    close. That stream used to be closed by the open thread, outside the lock
    and outside `_retiring`/`_closes_in_flight`, so the waiter woke on the
    open's notify, found nothing to close and answered True while the stream
    was registered and still closing -- the refresh then refused, exactly the
    outcome the wait exists to prevent, and `ensure_started` opened a second
    stream beside the first."""
    live_before = audio_devices.live_stream_count()
    warm, opened, opener = _superseded_open(monkeypatch)
    answers = _answers_with_registry(warm)
    closer = threading.Thread(target=answers.run, daemon=True)
    closer.start()
    time.sleep(0.2)
    try:
        assert closer.is_alive(), "it answered while the open was still in flight"
        opened[0].release_start.set()
        assert _wait_until(opened[0].closing.is_set)
        time.sleep(0.2)
        assert closer.is_alive(), "it answered while the stream was still closing"
        assert answers.seen == []
    finally:
        opened[0].release_start.set()
        opened[0].release_close.set()
        opener.join(timeout=5)
        closer.join(timeout=5)

    assert answers.seen == [(True, live_before)]
    assert opened[0].closed is True
    assert len(opened) == 1
    assert warm.is_running is False
    assert warm.is_opening is False


def test_warm_close_if_idle_cancels_the_reopen_a_pending_restart_scheduled(
    monkeypatch,
):
    """A restart requested during an open defers to the open's retry, and the
    retry read the generation *after* `close_if_idle` had bumped it -- so it
    passed the generation check and opened a fresh stream behind the caller's
    re-enumeration, which the bump-before-wait exists to make impossible."""
    live_before = audio_devices.live_stream_count()
    warm, opened, opener = _superseded_open(monkeypatch)
    warm.request_restart()
    answers = _answers_with_registry(warm)
    closer = threading.Thread(target=answers.run, daemon=True)
    closer.start()
    time.sleep(0.2)
    try:
        assert closer.is_alive()
        opened[0].release_start.set()
        assert _wait_until(opened[0].closing.is_set)
    finally:
        opened[0].release_start.set()
        opened[0].release_close.set()
        opener.join(timeout=5)
        closer.join(timeout=5)

    assert answers.seen == [(True, live_before)]
    time.sleep(0.2)
    assert len(opened) == 1, "the pending restart reopened behind the caller"
    assert warm.is_running is False
    assert warm.is_opening is False
    assert audio_devices.live_stream_count() == live_before


def test_the_warm_stream_names_the_device_its_open_is_resolving(monkeypatch):
    opened: list[_BlockingStartStream] = []

    def _factory(**kwargs):
        stream = _BlockingStartStream(**kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    warm = WarmMicrophoneStream(
        sample_rate=16000, channels=1, device_provider=lambda: ("mic-a", 3)
    )
    assert warm.opening_device_key is None
    opener = threading.Thread(target=warm.ensure_started, daemon=True)
    opener.start()
    try:
        assert _wait_until(lambda: opened and opened[0].started.is_set())
        assert warm.is_opening is True
        assert warm.opening_device_key == "mic-a"
    finally:
        for stream in opened:
            stream.release.set()
        opener.join(timeout=5)
    assert warm.opening_device_key is None
    assert warm.opened_device_key == "mic-a"
    warm.close()


class _BlockingCloseOnlyStream:
    """Opens at once, closes only when the test says so."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.closing = threading.Event()
        self.release_close = threading.Event()

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        self.closing.set()
        assert self.release_close.wait(timeout=5), "the test never released the close"
        self.closed = True


def _running_warm_stream_with_blocking_close(monkeypatch):
    opened: list[_BlockingCloseOnlyStream] = []

    def _factory(**kwargs):
        stream = _BlockingCloseOnlyStream(**kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    return warm, opened


def test_a_closed_warm_stream_refuses_to_reopen(monkeypatch):
    """`close` is terminal. The controller drops its reference to the stream
    it closes (keep_microphone_warm switched off, shutdown) and builds a
    fresh one when the feature returns, so an open that passes its gate
    afterwards is a microphone nothing references. The generation bump
    refuses only a reopen that carries a generation; a settings save's
    retry and the refresh worker's reopen carry none, and one parked behind
    the PortAudio guard while `close` ran opened after it -- measured:
    `_warm_mic_stream` None, one stream still registered after
    `shutdown()`, every re-enumeration refused for the rest of the session."""
    live_before = audio_devices.live_stream_count()
    warm, opened = _running_warm_stream_with_blocking_close(monkeypatch)
    opened[0].release_close.set()
    with audio_devices.portaudio_guard():
        opener = threading.Thread(target=warm.ensure_started, daemon=True)
        opener.start()
        time.sleep(0.1)
        warm.close()
    opener.join(timeout=5)
    assert not opener.is_alive()

    assert len(opened) == 1, "a closed stream reopened"
    assert warm.is_running is False
    assert audio_devices.live_stream_count() == live_before
    assert warm.ensure_started() is False
    assert len(opened) == 1


def test_warm_close_if_idle_counts_its_own_closes(monkeypatch):
    """Two `close_if_idle` calls at once -- two device notifications more
    than the settle interval apart, or Settings > Refresh during one. The
    second found nothing in flight, because the first closed outside the
    accounting, and answered True while the stream was still inside
    `close()` and registered: the re-enumeration it went on to run refused."""
    live_before = audio_devices.live_stream_count()
    warm, opened = _running_warm_stream_with_blocking_close(monkeypatch)
    first = _answers_with_registry(warm)
    second = _answers_with_registry(warm)
    first_thread = threading.Thread(target=first.run, daemon=True)
    first_thread.start()
    assert _wait_until(opened[0].closing.is_set)
    second_thread = threading.Thread(target=second.run, daemon=True)
    second_thread.start()
    time.sleep(0.2)
    try:
        assert second_thread.is_alive(), "it answered while the stream was closing"
        assert second.seen == []
    finally:
        opened[0].release_close.set()
        first_thread.join(timeout=5)
        second_thread.join(timeout=5)

    assert first.seen == [(True, live_before)]
    assert second.seen == [(True, live_before)]
    assert opened[0].closed is True


def test_an_open_waits_for_a_refresh_that_holds_the_portaudio_guard(monkeypatch):
    """The device-refresh worker holds the PortAudio guard across "close the
    idle stream, re-enumerate". An `ensure_started` arriving meanwhile -- a
    settings save's retry -- used to pass its gate first (`_stream` None,
    nothing starting) and open a second stream beside the one closing;
    `close_if_idle` had answered True and the re-enumeration then refused.
    The gate now sits behind the guard, so the open waits until the worker
    is done and finds the bumped generation and the fresh device list."""
    live_before = audio_devices.live_stream_count()
    warm, opened = _running_warm_stream_with_blocking_close(monkeypatch)
    answers = _answers_with_registry(warm)
    refresh_done = threading.Event()
    reenumerated_with: list[int] = []

    def _worker():
        with audio_devices.portaudio_guard():
            answers.run()
            # Stands in for `try_refresh_input_devices`: what it sees is
            # what decides whether the re-enumeration runs.
            reenumerated_with.append(audio_devices.live_stream_count())
            assert refresh_done.wait(timeout=5)

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    assert _wait_until(opened[0].closing.is_set)
    opener = threading.Thread(target=warm.ensure_started, daemon=True)
    opener.start()
    time.sleep(0.2)
    try:
        assert len(opened) == 1, "a second stream was opened beside the closing one"
        # Waiting for the guard, it has not claimed the open: a `close_if_idle`
        # arriving now has nothing to wait for, and the controller's save
        # path reads "not opening" rather than an open that has not begun.
        assert warm.is_opening is False
        opened[0].release_close.set()
        assert _wait_until(lambda: len(answers.seen) == 1)
        time.sleep(0.2)
        assert len(opened) == 1, "the open did not wait for the re-enumeration"
        assert opener.is_alive()
    finally:
        opened[0].release_close.set()
        refresh_done.set()
        worker.join(timeout=5)
        opener.join(timeout=5)

    assert answers.seen == [(True, live_before)]
    assert reenumerated_with == [live_before]
    assert len(opened) == 2
    assert warm.is_running is True
    # The reopened stream's `close` blocks like the first one's; release it
    # so the closing `close()` returns at once instead of at its 5 s timeout.
    opened[-1].release_close.set()
    warm.close()
    assert opened[-1].closed is True


def test_detach_restarts_under_the_lock_it_released_the_consumer_under(monkeypatch):
    """`detach` used to consume the pending restart, release the lock, and
    call `request_restart`, which bumped the generation on its own
    acquisition -- so a `close_if_idle` in between bumped and closed
    everything, and the restart's helper then reopened behind the caller's
    re-enumeration (forced schedule). The restart's bookkeeping now runs
    under the hold that released the consumer."""
    warm, opened = _running_warm_stream_with_blocking_close(monkeypatch)
    consumer = object()
    assert warm.attach(consumer, SYSTEM_DEFAULT_INPUT_DEVICE) is True
    warm.request_restart()
    assert warm._pending_restart is True

    def _not_this_way():
        raise AssertionError("detach must not restart through request_restart")

    monkeypatch.setattr(warm, "request_restart", _not_this_way)
    warm.detach(consumer)

    assert _wait_until(opened[0].closing.is_set)
    opened[0].release_close.set()
    assert _wait_until(lambda: len(opened) == 2)
    assert _wait_until(lambda: warm.is_running)
    # Release the reopened stream's blocking `close` (see above).
    opened[-1].release_close.set()
    warm.close()
    assert opened[-1].closed is True


def test_the_warm_stream_publishes_the_selected_device_before_resolving_it(
    monkeypatch,
):
    """`opening_device_key` was published from the *resolved* key, i.e. only
    after the device query -- milliseconds to seconds on the stacks this
    feature exists for. A save landing inside that query saw None, asked for
    no restart, and the open finished on the old microphone: `attach`
    refused it and every recording cold-opened until the next save."""
    resolving = threading.Event()
    release = threading.Event()

    def _device_provider():
        resolving.set()
        assert release.wait(timeout=5)
        return "mic-A", 3

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    warm = WarmMicrophoneStream(
        sample_rate=16000,
        channels=1,
        device_provider=_device_provider,
        selected_key_provider=lambda: "mic-A",
    )
    opener = threading.Thread(target=warm.ensure_started, daemon=True)
    opener.start()
    assert resolving.wait(timeout=5)
    try:
        assert warm.opening_device_key == "mic-A"
        assert warm.device_state() == (None, "mic-A", True)
    finally:
        release.set()
        opener.join(timeout=5)
    assert warm.opened_device_key == "mic-A"
    assert warm.device_state() == ("mic-A", None, False)
    warm.close()


def test_warm_close_if_idle_gives_up_on_a_close_that_never_finishes(monkeypatch):
    monkeypatch.setattr(WarmMicrophoneStream, "_CLOSE_WAIT_S", 0.2)
    warm = _warm_with_blocking_close(monkeypatch)
    warm.request_restart()
    first = _BlockingCloseStream.instances[0]
    assert _wait_until(first.closing.is_set)
    started = time.perf_counter()
    try:
        assert warm.close_if_idle() is False
        assert time.perf_counter() - started < 2.0
    finally:
        first.release.set()


def test_warm_restart_closes_on_the_calling_thread_when_no_helper_can_start(
    monkeypatch,
):
    """The retired stream stays reachable until something has closed it.

    It used to be handed to the helper's closure and nowhere else: a
    `Thread.start` that raised left the microphone open and registered for
    the process lifetime, with `close`, `close_if_idle` and `request_close`
    all finding `_stream` None, and the error escaped into the Qt slot.
    """
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    live_before = audio_devices.live_stream_count()
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True

    def _cannot_start(target, name):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(warm, "_spawn", _cannot_start)

    warm.request_restart()

    assert FakeInputStream.instances[0].closed is True
    assert audio_devices.live_stream_count() == live_before
    assert warm.is_running is False


def test_a_recording_stop_survives_a_helper_that_cannot_start(monkeypatch):
    """`detach` runs before the chunks are drained; it must not be able to raise."""
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()
    assert capture.uses_warm_stream is True
    capture._on_audio(np.full((160, 1), 0.25, dtype=np.float32), 160, None, None)
    warm.request_restart()  # deferred: a consumer is attached

    def _cannot_start(target, name):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(warm, "_spawn", _cannot_start)

    wav_bytes = capture.stop()

    assert len(wav_bytes) > 44
    assert FakeInputStream.instances[0].closed is True
    assert warm.is_running is False


def test_disabling_the_warm_stream_during_a_restart_leaves_nothing_open(monkeypatch):
    """`close` must cancel a restart helper's reopen, not race it.

    The helper closed the old stream and then reopened a fresh one after
    `request_close` had already run and the controller had dropped its
    reference: a microphone open for the process lifetime, invisible to
    shutdown, with every device re-enumeration refused.
    """
    live_before = audio_devices.live_stream_count()
    warm = _warm_with_blocking_close(monkeypatch)
    warm.request_restart()
    first = _BlockingCloseStream.instances[0]
    assert _wait_until(first.closing.is_set)

    warm.request_close()
    first.release.set()
    assert _wait_until(lambda: first.closed)
    time.sleep(0.3)

    assert len(_BlockingCloseStream.instances) == 1, "the helper reopened a stream"
    assert warm.is_running is False
    assert audio_devices.live_stream_count() == live_before


@pytest.mark.parametrize("failure", [RuntimeError, MemoryError])
def test_auto_stop_is_not_latched_off_by_a_thread_that_cannot_start(
    monkeypatch, failure
):
    """The latch was set before the delivery thread existed. A `MemoryError`
    is the same failure and was not caught, so it kept the latch set."""
    fired: list[int] = []
    capture = AudioCapture(
        sample_rate=16000,
        channels=1,
        vad=FakeVad(VadDecision(should_stop=True)),
        auto_stop_callback=lambda: fired.append(1),
    )
    real_thread = threading.Thread
    attempts: list[int] = []

    class _FailsOnce(real_thread):
        def start(self):
            attempts.append(1)
            if len(attempts) == 1:
                raise failure("can't start new thread")
            super().start()

    monkeypatch.setattr("stt_app.audio_capture.threading.Thread", _FailsOnce)
    chunk = np.full((160, 1), 0.25, dtype=np.float32)

    capture._on_audio(chunk, 160, None, None)
    assert fired == []
    capture._on_audio(chunk, 160, None, None)

    assert _wait_until(lambda: fired == [1])
    capture._on_audio(chunk, 160, None, None)
    time.sleep(0.05)
    assert fired == [1], "auto-stop fired twice"


def test_an_exception_in_the_audio_callback_never_escapes_to_portaudio():
    """Anything escaping the callback makes sounddevice abort the stream."""

    class _BrokenVad:
        def process_chunk(self, chunk):
            raise ValueError("boom")

        def reset(self):
            pass

    class _CountingLogger:
        def __init__(self):
            self.exceptions = 0

        def exception(self, *args, **kwargs):
            self.exceptions += 1

        def warning(self, *args, **kwargs):
            pass

    logger = _CountingLogger()
    capture = AudioCapture(
        sample_rate=16000, channels=1, vad=_BrokenVad(), logger=logger
    )
    chunk = np.full((160, 1), 0.25, dtype=np.float32)

    capture._on_audio(chunk, 160, None, None)
    capture._on_audio(chunk, 160, None, None)

    assert capture.callback_count == 2, "the audio itself was kept"
    assert logger.exceptions == 1, "logged once, not per block"


def test_the_callback_failure_log_re_arms_for_the_next_capture(monkeypatch):
    """Once per capture, not once per object: a reused capture that failed in
    an earlier recording stayed silent for every later one."""
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)

    class _BrokenVad:
        def process_chunk(self, chunk):
            raise ValueError("boom")

        def reset(self):
            pass

    class _CountingLogger:
        def __init__(self):
            self.exceptions = 0

        def exception(self, *args, **kwargs):
            self.exceptions += 1

        def warning(self, *args, **kwargs):
            pass

        def info(self, *args, **kwargs):
            pass

        def debug(self, *args, **kwargs):
            pass

    logger = _CountingLogger()
    capture = AudioCapture(
        sample_rate=16000, channels=1, vad=_BrokenVad(), logger=logger
    )
    chunk = np.full((160, 1), 0.25, dtype=np.float32)
    capture.start()
    capture._on_audio(chunk, 160, None, None)
    capture._on_audio(chunk, 160, None, None)
    capture.stop()
    assert logger.exceptions == 1

    capture.start()
    capture._on_audio(chunk, 160, None, None)
    capture.stop()
    assert logger.exceptions == 2, "the second capture's failure was not logged"


def test_late_warm_callback_cannot_write_into_next_recording(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started()
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    chunk = np.ones((160, 1), dtype=np.float32) * 0.25

    capture.start()
    old_callback = warm._consumer
    assert old_callback is not None
    capture.stop()
    capture.start()
    new_callback = warm._consumer
    assert new_callback is not None

    old_callback(chunk, 160, None, None)
    assert capture._chunks == []
    new_callback(chunk, 160, None, None)
    assert len(capture._chunks) == 1
    capture.stop()
    warm.close()


def test_retired_native_warm_callback_cannot_feed_the_replacement(monkeypatch):
    warm, streams = _running_warm_stream_with_blocking_close(monkeypatch)
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    old_callback = streams[0].kwargs["callback"]
    chunk = np.full((160, 1), 0.25, dtype=np.float32)

    try:
        warm.request_restart()
        assert streams[0].closing.wait(timeout=2)
        assert warm.ensure_started()
        new_callback = streams[1].kwargs["callback"]

        old_callback(chunk, 160, None, None)
        capture.start()
        was_delivering_at_attach = capture.is_delivering_audio
        old_callback(chunk, 160, None, None)
        blocks_from_old = capture.callback_count
        new_callback(chunk, 160, None, None)
        total_blocks = capture.callback_count

        assert not was_delivering_at_attach
        assert blocks_from_old == 0
        assert total_blocks == 1
    finally:
        capture.stop(drain=False)
        for stream in streams:
            stream.release_close.set()
        warm.close()


@pytest.mark.parametrize("warm", [False, True])
def test_the_device_index_is_resolved_inside_the_portaudio_guard(monkeypatch, warm):
    """Resolve and open must be one critical section, not two.

    A PortAudio index is only valid until the next re-enumeration, and
    `try_refresh_input_devices` performs exactly that under this same lock,
    from the device-change worker thread. Resolving outside the guard left a
    gap between the two: a hot-plug arriving in it renumbered the devices and
    the recording then opened whatever now sat at the old index -- a different
    microphone, with nothing reported. Measured before the fix: the guard was
    held for the open and not for the resolve, in both the cold and the warm
    path.
    """
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    monkeypatch.setattr(
        "stt_app.audio_capture.input_stream_extra_settings",
        lambda device_index: None,
    )
    FakeInputStream.instances = []
    held_during_resolve: list[bool] = []

    def note_and_resolve():
        held_during_resolve.append(audio_devices._portaudio_lock._is_owned())
        return 3

    if warm:
        stream = WarmMicrophoneStream(
            device_provider=lambda: ("mic", note_and_resolve())
        )
        stream.ensure_started()
    else:
        stream = AudioCapture(device_resolver=note_and_resolve)
        stream.start()

    try:
        assert held_during_resolve == [True], (
            "the device index was resolved outside the guard that protects it "
            "from a concurrent re-enumeration"
        )
        assert audio_devices._portaudio_lock._is_owned() is False, (
            "the guard was still held after the open"
        )
    finally:
        if warm:
            stream.close()
        else:
            stream.stop()


def test_cold_open_passes_extra_settings_for_explicit_device(monkeypatch):
    """Explicitly selected (WASAPI) devices need host-API stream settings.

    Without them, WASAPI shared mode rejects the app's 16 kHz capture rate
    with paInvalidSampleRate (-9997) when the endpoint mix format differs.
    """
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    sentinel = object()
    seen: list[int | None] = []

    def fake_extra_settings(device_index):
        seen.append(device_index)
        return sentinel

    monkeypatch.setattr(
        "stt_app.audio_capture.input_stream_extra_settings",
        fake_extra_settings,
    )
    capture = AudioCapture(
        sample_rate=16000,
        channels=1,
        device_resolver=lambda: 7,
    )

    capture.start()

    assert seen == [7]
    assert FakeInputStream.instances[0].kwargs["device"] == 7
    assert FakeInputStream.instances[0].kwargs["extra_settings"] is sentinel
    capture.stop()


def test_warm_open_passes_extra_settings_for_explicit_device(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    sentinel = object()

    monkeypatch.setattr(
        "stt_app.audio_capture.input_stream_extra_settings",
        lambda device_index: sentinel if device_index == 7 else None,
    )
    warm = WarmMicrophoneStream(
        sample_rate=16000,
        channels=1,
        device_provider=lambda: ("USB Microphone", 7),
    )

    assert warm.ensure_started()

    assert FakeInputStream.instances[0].kwargs["device"] == 7
    assert FakeInputStream.instances[0].kwargs["extra_settings"] is sentinel
    warm.close()


@pytest.mark.parametrize(
    ("label", "raised", "repairable"),
    [
        (
            "PortAudio is not answering",
            audio_devices.AudioSystemUnavailableError,
            True,
        ),
        (
            "Windows has no recording device",
            audio_devices.NoInputDeviceError,
            False,
        ),
    ],
)
def test_start_marks_only_the_repairable_failure_as_repairable(
    monkeypatch, label, raised, repairable
):
    """The flag is what lets the controller re-enumerate instead of giving up.

    Both failures reach the user as an `AudioCaptureError` carrying the same
    text they were raised with, but only one of them describes a state this
    app put PortAudio into and can undo.
    """

    def _resolver():
        raise raised()

    capture = AudioCapture(device_resolver=_resolver)

    with pytest.raises(AudioCaptureError) as excinfo:
        capture.start()

    assert excinfo.value.audio_system_unavailable is repairable, label
    assert str(excinfo.value) == str(raised()), (
        "the original wording must survive the wrapping"
    )
    assert not capture.is_recording


class _TimedCloseStream:
    """Opens at once; each close sleeps for the next entry of `close_delays`."""

    close_delays: list = []

    def __init__(self, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        delays = _TimedCloseStream.close_delays
        if delays:
            time.sleep(delays.pop(0))


class _HeldOpenStream(_TimedCloseStream):
    """Its constructor blocks until `release` is set: an open in flight."""

    release = threading.Event()

    def __init__(self, **kwargs):
        assert _HeldOpenStream.release.wait(timeout=10)
        super().__init__(**kwargs)


def test_warm_close_if_idle_budgets_the_wait_after_its_own_close(monkeypatch):
    """`_CLOSE_WAIT_S` bounds the wait for another thread's work, not the
    closes this call performs itself -- but one absolute deadline taken at
    entry was spent by the own close first, so an open in flight that would
    have finished moments after it was not waited for at all: the call
    answered False, the refresh worker deferred the re-enumeration, and the
    log blamed a stack that had finished its close. The own close re-arms
    the budget."""
    monkeypatch.setattr(WarmMicrophoneStream, "_CLOSE_WAIT_S", 0.6)
    held = threading.Event()

    def _factory(**kwargs):
        if held.is_set():
            return _HeldOpenStream(**kwargs)
        return _TimedCloseStream(**kwargs)

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    _TimedCloseStream.close_delays = [0.7]
    _HeldOpenStream.release = threading.Event()
    live_before = audio_devices.live_stream_count()
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True

    def _open_during_the_own_close():
        time.sleep(0.15)
        held.set()
        warm.ensure_started()

    def _finish_the_open():
        time.sleep(1.0)
        _HeldOpenStream.release.set()

    opener = threading.Thread(target=_open_during_the_own_close, daemon=True)
    releaser = threading.Thread(target=_finish_the_open, daemon=True)
    opener.start()
    releaser.start()
    started = time.perf_counter()
    try:
        answer = warm.close_if_idle()
        elapsed = time.perf_counter() - started
    finally:
        _HeldOpenStream.release.set()
        opener.join(timeout=5)
        releaser.join(timeout=5)

    assert answer is True, f"gave up after {elapsed:.2f}s with an open in flight"
    assert elapsed >= 0.95, "it answered before the open in flight had finished"
    assert audio_devices.live_stream_count() == live_before
    assert warm.is_running is False
    _TimedCloseStream.close_delays = []


def test_warm_close_if_idle_re_arms_the_budget_after_a_wait_then_an_own_close(
    monkeypatch,
):
    """The budget is armed when the first wait starts, so an own close that
    comes *before* any wait is covered by that alone (the test above). Armed
    once and never again, a wait, then an own close longer than the budget,
    then a second open in flight gave up at once: the second wait found the
    deadline the first wait had armed already spent by the close in between,
    answered False and logged busy for a stack that had finished. Each own
    close re-arms it, so the second open is waited for and closed.

    The sequence: a restart helper is closing the first stream when
    `close_if_idle` enters (the wait that arms the budget); a generation-less
    open -- the settings save's retry -- lands after the bump and publishes a
    stream, which `close_if_idle` retires and closes itself for 0.7 s against
    a 0.6 s budget; a third open starts during that close and finishes after
    it. An open in flight *at entry* would not do: the bump supersedes it and
    it retires its own stream on its own thread, which is another thread's
    close and rightly bounded by one budget."""
    monkeypatch.setattr(WarmMicrophoneStream, "_CLOSE_WAIT_S", 0.6)
    third_open = threading.Event()
    opens: list = []

    def _factory(**kwargs):
        opens.append(kwargs)
        if len(opens) == 3:
            assert third_open.wait(timeout=10)
        return _TimedCloseStream(**kwargs)

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    # the helper's close of the first stream, then the own close of the second
    _TimedCloseStream.close_delays = [0.4, 0.7]
    live_before = audio_devices.live_stream_count()
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    warm.request_restart()
    assert _wait_until(lambda: warm._closes_in_flight == 1), "no close in flight"

    def _open_after_the_bump():
        time.sleep(0.1)
        warm.ensure_started()

    def _open_during_the_own_close():
        time.sleep(0.5)
        warm.ensure_started()

    def _finish_the_third_open():
        time.sleep(1.3)
        third_open.set()

    threads = [
        threading.Thread(target=_open_after_the_bump, daemon=True),
        threading.Thread(target=_open_during_the_own_close, daemon=True),
        threading.Thread(target=_finish_the_third_open, daemon=True),
    ]
    for thread in threads:
        thread.start()
    started = time.perf_counter()
    try:
        answer = warm.close_if_idle()
        elapsed = time.perf_counter() - started
    finally:
        third_open.set()
        for thread in threads:
            thread.join(timeout=5)

    assert len(opens) == 3, f"expected three opens, saw {len(opens)}"
    assert answer is True, f"gave up after {elapsed:.2f}s with the third open in flight"
    assert elapsed >= 1.25, "it answered before the third open had finished"
    assert audio_devices.live_stream_count() == live_before
    assert warm.is_running is False
    _TimedCloseStream.close_delays = []


def test_warm_close_if_idle_does_not_re_arm_for_a_close_a_helper_took_first(
    monkeypatch,
):
    """The re-arm ran after every pass through the retiring branch, whether
    or not this call closed anything -- and a stream a helper popped in the
    gap between the branch and `_close_retiring` is that helper's close,
    another thread's work, which the one budget is meant to bound. Each such
    pass granted a fresh budget, so a second actor handing a stream over
    every budget-minus-epsilon kept the call from ever answering (measured:
    True after 2.59 s against a 0.4 s budget, no busy line). The re-arm
    follows an own close only, and the hand-overs run the budget out.

    Forced schedule: `_close_retiring` is wrapped so a helper thread runs the
    real one first and the call's own real one then finds nothing."""
    monkeypatch.setattr(WarmMicrophoneStream, "_CLOSE_WAIT_S", 0.4)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _TimedCloseStream)
    _TimedCloseStream.close_delays = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    real_close_retiring = warm._close_retiring
    helpers: list = []

    def _a_helper_gets_there_first():
        helper = threading.Thread(target=real_close_retiring, daemon=True)
        helper.start()
        helpers.append(helper)
        assert _wait_until(lambda: not warm._retiring), (
            "the helper did not take the stream"
        )
        return real_close_retiring()

    monkeypatch.setattr(warm, "_close_retiring", _a_helper_gets_there_first)
    stop = threading.Event()

    def _hand_streams_over():
        for _ in range(8):
            if stop.wait(0.3):
                return
            with warm._idle:
                warm._retiring.append(_TimedCloseStream())
                warm._idle.notify_all()

    # A close in flight at entry, so the call waits and arms its budget.
    with warm._idle:
        warm._closes_in_flight += 1
    producer = threading.Thread(target=_hand_streams_over, daemon=True)
    producer.start()
    started = time.perf_counter()
    try:
        answer = warm.close_if_idle()
        elapsed = time.perf_counter() - started
    finally:
        stop.set()
        with warm._idle:
            warm._closes_in_flight -= 1
            warm._idle.notify_all()
        producer.join(timeout=5)
        for helper in helpers:
            helper.join(timeout=5)

    assert answer is False, (
        f"answered True after {elapsed:.2f}s with hand-overs every 0.3 s"
    )
    assert elapsed < 1.0, f"the hand-overs re-armed the budget: {elapsed:.2f}s"
    assert len(helpers) >= 1, "no hand-over reached the retiring branch"


def test_warm_close_if_idle_gives_up_on_a_restart_storm_after_a_few_own_closes(
    monkeypatch,
):
    """Each own close re-arms the budget, so a producer that lands a new
    stream during every close kept the call closing for as long as it kept
    producing (25 restarts: 3.14 s against a 0.4 s budget). The own closes are
    capped; past the cap the call answers False like any other wait that ran
    out, and the deferred refresh reopens."""
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _TimedCloseStream)
    _TimedCloseStream.close_delays = []
    live_before = audio_devices.live_stream_count()
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    real_close_retiring = warm._close_retiring
    restarts: list[int] = []

    def _close_then_restart():
        closed = real_close_retiring()
        if len(restarts) < 50:
            restarts.append(1)
            warm.ensure_started()  # a generation-less open lands mid-close
        return closed

    monkeypatch.setattr(warm, "_close_retiring", _close_then_restart)
    try:
        answer = warm.close_if_idle()
    finally:
        monkeypatch.setattr(warm, "_close_retiring", real_close_retiring)
        warm.close()

    assert answer is False
    assert len(restarts) <= WarmMicrophoneStream._MAX_OWN_CLOSES
    assert audio_devices.live_stream_count() == live_before


def test_warm_close_waits_for_a_close_a_helper_has_in_flight(monkeypatch):
    """`close()` drained `_retiring` and returned while a restart helper was
    still inside `stream.close()`, so the registry was not clear when it
    answered."""
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _TimedCloseStream)
    _TimedCloseStream.close_delays = [0.5]
    live_before = audio_devices.live_stream_count()
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    warm.request_restart()
    assert _wait_until(lambda: warm._closes_in_flight == 1), "no close in flight"

    warm.close()

    assert warm._closes_in_flight == 0
    assert audio_devices.live_stream_count() == live_before


def test_warm_close_gives_up_on_a_helper_close_that_never_finishes(monkeypatch):
    monkeypatch.setattr(WarmMicrophoneStream, "_CLOSE_JOIN_S", 0.2)
    warm = _warm_with_blocking_close(monkeypatch)
    warm.request_restart()
    first = _BlockingCloseStream.instances[0]
    assert _wait_until(first.closing.is_set)
    started = time.perf_counter()
    try:
        warm.close()
        assert time.perf_counter() - started < 2.0
    finally:
        first.release.set()


# ---------------------------------------------------------------------------
# A starved callback thread (100% CPU, an endpoint scanner, the GIL held
# elsewhere): audio piles up in PortAudio's buffer and arrives late, in a burst.
# ---------------------------------------------------------------------------


class _Clock:
    """Stands in for `audio_capture._clock`; tests move it by hand."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _block(frames: int = 1600, value: float = 0.1) -> np.ndarray:
    return np.full((frames, 1), value, dtype=np.float32)


def _wav_frames(wav_bytes: bytes) -> int:
    if not wav_bytes:
        return 0
    with wave.open(BytesIO(wav_bytes), "rb") as wav_file:
        return wav_file.getnframes()


class _Overflow:
    """The part of sounddevice's `CallbackFlags` the capture reads."""

    input_overflow = True

    def __bool__(self) -> bool:
        return True

    def __str__(self) -> str:
        return "input overflow"


def _cold_capture(monkeypatch, clock: _Clock, **kwargs):
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    capture = AudioCapture(sample_rate=16000, channels=1, **kwargs)
    capture.start()
    return capture, FakeInputStream.instances[-1].kwargs["callback"]


def test_every_input_stream_asks_for_a_buffer_that_outlasts_a_stall(monkeypatch):
    """Both opens -- the cold capture's and the warm stream's -- request
    `AUDIO_INPUT_BUFFER_S` as PortAudio's suggested latency.

    Without it PortAudio takes the device's "high" default: 0.18 s on MME
    (the system-default path), 0.01 s on WASAPI. Measured on HomeBase
    (2026-10-10) with the callback blocked for 10 s, that lost 10.1 s (MME)
    and 9.9 s (WASAPI) of a 13 s recording -- WASAPI without setting the
    overflow flag -- while a 12 s buffer lost nothing, and an unstalled run
    delivered the same frames with the same first-callback delay at every
    size."""
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    cold = AudioCapture(sample_rate=16000, channels=1)
    cold.start()
    try:
        assert [s.kwargs.get("latency") for s in FakeInputStream.instances] == [
            AUDIO_INPUT_BUFFER_S,
            AUDIO_INPUT_BUFFER_S,
        ]
    finally:
        cold.stop()
        warm.close()


def test_a_device_that_refuses_the_large_buffer_still_records(monkeypatch, caplog):
    """A driver that rejects the requested buffer must not turn every
    recording into an error: the open is retried with the device default,
    and the log says so."""
    opens: list[dict] = []

    def _factory(**kwargs):
        opens.append(kwargs)
        if "latency" in kwargs:
            raise sd.PortAudioError("Invalid buffer size")
        return FakeInputStream(**kwargs)

    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    FakeInputStream.instances = []
    logger = logging.getLogger("test.audio_capture.buffer")
    capture = AudioCapture(sample_rate=16000, channels=1, logger=logger)
    with caplog.at_level(logging.WARNING, logger=logger.name):
        capture.start()
    try:
        assert capture.is_recording
        assert [("latency" in kwargs) for kwargs in opens] == [True, False]
        assert "audio_input_buffer_refused" in caplog.text
    finally:
        capture.stop()


def test_stop_collects_the_backlog_a_stalled_callback_delivers_late(monkeypatch):
    """The user stops while the callback thread is stalled: the seconds
    since the stall sit in PortAudio's buffer, and `stream.stop()` discards
    them (measured on HomeBase: stop requested 2.0 s in, during a 3 s stall,
    kept 1.1 s; waiting for the backlog first kept 4.1-4.3 s). So `stop`
    waits, bounded, for audio up to the moment it was called -- and not
    beyond it: the burst below carries more than that, and the recording
    must end where the user stopped it, give or take one block."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    clock.now += 0.1
    callback(_block(), 1600, None, None)
    clock.now += 5.0  # the callback thread is stalled; the user stops here

    def _burst():
        time.sleep(0.2)
        for _ in range(80):
            callback(_block(), 1600, None, None)

    burst = threading.Thread(target=_burst, daemon=True)
    burst.start()
    wav_bytes = capture.stop()
    burst.join(timeout=5)

    frames = _wav_frames(wav_bytes)
    # 5.1 s were due at the stop; the wait ends within one block of that, and
    # nothing past the block that crosses it is kept.
    assert frames >= int(5.1 * 16000) - 1600, f"only {frames / 16000:.2f}s kept"
    assert frames <= int(5.1 * 16000) + 1600, f"{frames / 16000:.2f}s kept"


def test_stop_on_a_healthy_stream_neither_waits_nor_changes_the_audio(monkeypatch):
    """Blocks arriving on time leave no backlog, so `stop` returns at once
    with exactly the frames that arrived: the stall handling must not move a
    healthy machine's stop by a millisecond."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 31):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now += 0.08

    started = time.perf_counter()
    wav_bytes = capture.stop()

    assert time.perf_counter() - started < 0.1
    assert _wav_frames(wav_bytes) == 30 * 1600


def test_stop_gives_up_on_a_backlog_that_never_arrives(monkeypatch):
    """Audio lost before it reached the buffer never arrives: the wait ends
    at `AUDIO_STOP_DRAIN_MAX_S` (it runs on the Qt thread), and the
    recording keeps what it has."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.3)
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    clock.now += 0.1
    callback(_block(), 1600, None, None)
    clock.now += 5.0

    started = time.perf_counter()
    wav_bytes = capture.stop()

    assert 0.25 <= time.perf_counter() - started < 1.0
    assert _wav_frames(wav_bytes) == 1600


def _slow_burst_capture(monkeypatch):
    """A second of steady audio, then a stall with the stop 3 s in."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now = 103.0
    return capture, callback


def _deliver_slowly(callback, blocks: int):
    """A burst draining at about 3x real time: a 0.1 s block every ~30 ms."""

    def _deliver():
        time.sleep(0.05)
        for _ in range(blocks):
            callback(_block(), 1600, None, None)
            time.sleep(0.03)

    return _deliver


def test_the_wait_goes_on_while_a_slow_burst_still_catches_up(monkeypatch):
    """Review round 2 P3: under contention MME drains a burst at only about
    twice real time, so a long backlog outlasts `AUDIO_STOP_DRAIN_MAX_S`
    while it is still arriving faster than it was captured -- and the fixed
    deadline cut it off. The deadline moves on while that holds."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.3)
    capture, callback = _slow_burst_capture(monkeypatch)

    frames, _waited = _stop_during_a_stall(capture, _deliver_slowly(callback, 25))

    assert frames >= 29 * 1600, f"only {frames / 16000:.2f}s of 3.00 s kept"


def test_a_catching_up_burst_is_waited_for_no_longer_than_the_hard_limit(
    monkeypatch,
):
    """The moving deadline still ends at the first-callback watchdog's hard
    limit: the wait holds the Qt thread."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.3)
    monkeypatch.setattr(
        audio_capture_module, "AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS", 400
    )
    capture, callback = _slow_burst_capture(monkeypatch)

    _frames, waited = _stop_during_a_stall(capture, _deliver_slowly(callback, 25))

    assert 0.35 <= waited < 0.6


def test_the_capture_tells_whether_its_stop_will_wait(monkeypatch):
    """The controller paints "Collecting the microphone's delayed audio"
    before a stop that will hold the Qt thread, and only then."""
    capture, callback = _slow_burst_capture(monkeypatch)
    assert capture.backlog_wait_expected() is True
    capture.stop(drain=False)
    assert capture.backlog_wait_expected() is False

    clock = _Clock()
    healthy, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now += 0.05
    assert healthy.backlog_wait_expected() is False
    healthy.stop()

    starved, _callback = _running_capture(monkeypatch, clock)
    clock.now += 3.0
    assert starved.backlog_wait_expected() is True
    starved.stop(drain=False)


def test_the_wait_lets_a_permanent_loss_settle_before_it_cuts(monkeypatch):
    """Real MME microphone, 0.01 s buffer, stall 1-5 s, stop at 3 s: the
    stall's audio is lost, the stream runs in real time from 5 s, and its
    deficit settles a second later -- after the 3 s deadline, so the wait
    ended unsettled and kept 0.8 s said after the stop (1.90 s for 1.0 s).
    The deadline moves on while blocks keep coming."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.3)
    capture, callback = _slow_burst_capture(monkeypatch)
    clock = audio_capture_module._clock

    def _deliver():
        time.sleep(0.1)
        for index in range(1, 31):  # the stream is back, in real time
            clock.now = 105.0 + index / 10
            callback(_block(), 1600, None, _Overflow() if index == 1 else None)
            time.sleep(0.1)  # and in real time, so the wait sees 1x

    frames, waited = _stop_during_a_stall(capture, _deliver)

    assert frames <= 11 * 1600, f"{frames / 16000:.2f}s kept for 1.0 s spoken"
    assert waited < 2.5


def test_a_backlog_that_first_arrives_at_real_time_pace_is_still_collected(
    monkeypatch,
):
    """Real MME microphone under 16 CPU burners plus a busy Python thread
    (2026-10-10): after a 4 s stall the stream delivered at exactly
    real-time pace for 1-2 s, the deficit flat at 4 s, and only then sent
    the backlog as a burst. So a steady second is no proof of a loss:
    without the overflow flag MME raises for dropped audio, a deficit the
    buffer can hold is owed, and the wait goes on while blocks keep
    coming. Settled on pace alone, 4 of 5 runs kept 1.0-1.1 of 3.0 s."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.3)
    capture, callback = _slow_burst_capture(monkeypatch)
    clock = audio_capture_module._clock

    def _deliver():
        time.sleep(0.05)
        for index in range(1, 16):  # 1.5 s at real-time pace, in real time
            clock.now = 105.0 + index / 10
            callback(_block(), 1600, None, None)
            time.sleep(0.1)
        for _ in range(40):  # then the rest, back to back
            callback(_block(), 1600, None, None)

    frames, _waited = _stop_during_a_stall(capture, _deliver)

    assert 29 * 1600 <= frames <= 30 * 1600, f"{frames / 16000:.2f}s of 3.00 s kept"


def test_a_refused_buffer_settles_a_loss_without_an_overflow_flag(monkeypatch):
    """A driver that refused the 20 s buffer runs on its default of about
    0.1-0.2 s, which a deficit of seconds cannot be waiting in: lost, flag
    or no flag (WASAPI drops without one, measured 2026-10-10)."""

    def _factory(**kwargs):
        if "latency" in kwargs:
            raise sd.PortAudioError("Invalid buffer size")
        return FakeInputStream(**kwargs)

    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _factory)
    FakeInputStream.instances = []
    capture = AudioCapture(sample_rate=16000, channels=1)
    capture.start()
    callback = FakeInputStream.instances[-1].kwargs["callback"]
    for index in [*range(1, 11), *range(61, 73)]:  # five seconds lost, no flag
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now += 0.05

    started = time.perf_counter()
    wav_bytes = capture.stop()

    assert time.perf_counter() - started < 0.1
    assert _wav_frames(wav_bytes) == 22 * 1600


def test_a_stop_without_drain_keeps_what_arrived_at_once(monkeypatch):
    """A cancel, an abort or a quit (`drain=False`) does not wait for the
    backlog the user's stop would collect."""
    capture, _callback = _slow_burst_capture(monkeypatch)

    started = time.perf_counter()
    wav_bytes = capture.stop(drain=False)

    assert time.perf_counter() - started < 0.1
    assert _wav_frames(wav_bytes) == 10 * 1600


def test_a_stall_outlasting_the_budget_is_waited_for_from_its_start(monkeypatch):
    """Review round 3 F2 (real MME and WASAPI microphone): a 10 s stall
    starting 1 s in, stop at 4 s. With a block already received the wait
    was `AUDIO_STOP_DRAIN_MAX_S`, and its extensions need arriving blocks,
    so it gave up 3 s after the stop with nothing recovered: 1.0 of 4.0 s
    kept. A stream PortAudio still runs is waited for up to the hard limit
    counted from the stall's start (the last block), as a stream that never
    delivered is from its start."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.3)
    monkeypatch.setattr(
        audio_capture_module, "AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS", 2_500
    )
    clock = _Clock()
    capture, callback = _running_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now = 102.0  # the stop, 1.0 s into the stall

    def _deliver():
        time.sleep(1.0)  # the stall goes on well past the 0.3 s budget
        for _ in range(30):
            callback(_block(), 1600, None, None)

    frames, waited = _stop_during_a_stall(capture, _deliver)

    assert 19 * 1600 <= frames <= 20 * 1600, f"{frames / 16000:.2f}s of 2.00 s kept"
    assert waited < 1.4


def test_a_stall_longer_than_the_hard_limit_ends_the_wait_there(monkeypatch):
    """The hard limit still bounds the Qt thread's wait, counted from the
    stall's start: 2.5 s, of which 1.0 s had passed at the stop."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.3)
    monkeypatch.setattr(
        audio_capture_module, "AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS", 2_500
    )
    clock = _Clock()
    capture, callback = _running_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now = 102.0

    started = time.perf_counter()
    wav_bytes = capture.stop()

    assert 1.4 <= time.perf_counter() - started < 1.9
    assert _wav_frames(wav_bytes) == 10 * 1600


def test_a_stall_the_buffer_could_not_hold_is_evidence_of_a_loss(monkeypatch):
    """Review round 3 F1 (real WASAPI microphone): asked for 20 s, WASAPI
    holds about 18 s (an 18 s stall lost 0.10 s, a 24 s one 6.0 s), raises
    no overflow flag, and reports `stream.latency` 20.1. Without evidence
    the 6 s never settled, and every later stop waited while blocks came
    and kept what was said after it (24 s stall, stop at 29 s: waited
    5.99 s, 6 s spoken after the stop kept). A gap between blocks of
    `AUDIO_BUFFER_EVIDENCE_RATIO` of the buffer or more is that evidence."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now = 125.0  # a 24 s stall, of which 18 s were buffered
    for _ in range(180):
        callback(_block(), 1600, None, None)
    for index in range(1, 13):
        clock.now = 125.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now += 0.05

    started = time.perf_counter()
    wav_bytes = capture.stop()

    assert time.perf_counter() - started < 0.1
    assert _wav_frames(wav_bytes) == 202 * 1600


def test_pre_attach_audio_is_capped_at_what_the_buffer_holds():
    """Review round 3 F1: a warm stream silent for 19 s at the attach can
    deliver at most what the buffer held (about 18 s on WASAPI); counting
    19 s towards the stop moment kept audio said after the stop."""
    timing = audio_capture_module._CaptureTiming(16000)
    timing.warm_attach_gap_s = 19.0

    assert timing.pre_attach_s() == pytest.approx(
        AUDIO_INPUT_BUFFER_S * audio_capture_module.AUDIO_BUFFER_EVIDENCE_RATIO
    )


def test_without_evidence_only_what_the_buffer_could_not_hold_is_lost():
    """Review round 4: an 18 s deficit with no overflow flag and no gap
    settles only its excess over the ~17 s the buffer is relied on to hold
    (WASAPI held about 18 s of 20); the whole buffer would settle nothing."""
    timing = audio_capture_module._CaptureTiming(16000)

    timing._settle(18.0)

    reliable_s = AUDIO_INPUT_BUFFER_S * audio_capture_module.AUDIO_BUFFER_EVIDENCE_RATIO
    assert timing.settled_deficit_s == pytest.approx(18.0 - reliable_s)


class _StoppedStream(FakeInputStream):
    """PortAudio reports the stream no longer active (its device went away)."""

    active = False


def test_stop_does_not_wait_for_a_stream_portaudio_reports_stopped(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _StoppedStream)
    capture = AudioCapture(sample_rate=16000, channels=1)
    capture.start()
    callback = FakeInputStream.instances[-1].kwargs["callback"]
    clock.now += 0.1
    callback(_block(), 1600, None, None)
    clock.now += 5.0

    started = time.perf_counter()
    assert _wav_frames(capture.stop()) == 1600
    assert time.perf_counter() - started < 0.1


def test_stop_after_a_permanent_loss_neither_waits_nor_keeps_later_audio(
    monkeypatch,
):
    """Review F2: audio lost for good (a stall longer than the buffer, a
    driver that refused it) leaves the audio behind the wall clock for the
    rest of the recording, while the stream itself is back to real time.
    The frame-count cutoff then read the gap as a backlog: every stop held
    the Qt thread the full 3 s and kept about 3 s spoken after it (measured
    on the real MME microphone with a 0.01 s buffer and a 5 s stall). A
    deficit that stayed put while blocks arrived at real-time pace for a
    second, after the overflow flag MME raises for dropped audio, is
    settled -- lost, not owed -- and the stop owes nothing."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    for index in range(61, 73):  # five seconds are gone for good, flagged
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, _Overflow() if index == 61 else None)
    clock.now += 0.05

    started = time.perf_counter()
    wav_bytes = capture.stop()

    assert time.perf_counter() - started < 0.1
    assert _wav_frames(wav_bytes) == 22 * 1600


def test_the_backlog_wait_refuses_audio_captured_after_the_stop(monkeypatch):
    """The stop lands in a stall after a loss: the burst is old audio and is
    kept, but once blocks arrive at real-time pace again, a block arriving a
    block's length after the stop was captured after it -- refused, and the
    wait ends. With the frame-count cutoff alone the lost seconds were
    filled up with what was said after the stop."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now = 103.0  # the stop, during a stall

    def _deliver():
        time.sleep(0.2)
        for index in range(5):  # the burst, back to back, after a loss
            callback(_block(), 1600, None, _Overflow() if index == 0 else None)
        for index in range(1, 31):  # then real-time pace
            clock.now = 103.0 + index / 10
            callback(_block(), 1600, None, None)
            time.sleep(0.002)

    deliverer = threading.Thread(target=_deliver, daemon=True)
    deliverer.start()
    started = time.perf_counter()
    wav_bytes = capture.stop()
    waited = time.perf_counter() - started
    deliverer.join(timeout=5)

    frames = _wav_frames(wav_bytes)
    assert frames <= 16 * 1600, f"{frames / 16000:.2f}s kept, 1.5 s arrived by the stop"
    assert frames >= 15 * 1600
    assert waited < 1.0


def _stop_during_a_stall(capture, deliver) -> tuple[int, float]:
    """Runs `deliver` on another thread while `capture.stop()` waits; returns
    the frames kept and the seconds the stop took."""
    deliverer = threading.Thread(target=deliver, daemon=True)
    deliverer.start()
    started = time.perf_counter()
    wav_bytes = capture.stop()
    waited = time.perf_counter() - started
    deliverer.join(timeout=5)
    return _wav_frames(wav_bytes), waited


def test_a_burst_slowed_down_by_load_is_collected_up_to_the_stop(monkeypatch):
    """Review round 2 P1: the burst after a stall comes back to back only on
    an idle machine (MME blocks ~31 ms apart). Under CPU load, or with a
    busy Python thread holding the GIL, its blocks came 46-130 ms apart,
    which a single-gap pace test read as a caught-up stream: the rest of
    the burst was refused (stall 1-5 s, stop at 3 s: 1.1-1.7 s kept of
    3.0 s, real MME microphone). Here the blocks come 60 ms apart."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now = 103.0  # the stop, during a stall from 1 s to 5 s

    def _deliver():
        time.sleep(0.2)
        for index in range(40):  # the audio from 1 s to 5 s
            clock.now = 105.0 + index * 0.06
            callback(_block(), 1600, None, None)
            time.sleep(0.001)
        for index in range(1, 21):
            clock.now = 107.4 + index / 10
            callback(_block(), 1600, None, None)

    frames, _waited = _stop_during_a_stall(capture, _deliver)

    assert 29 * 1600 <= frames <= 30 * 1600, f"{frames / 16000:.2f}s of 3.00 s kept"


def test_a_pause_in_the_middle_of_a_burst_does_not_end_the_wait(monkeypatch):
    """Review round 2 P1: a single block a block length after its
    predecessor decides nothing -- the callback thread is preempted for
    100 ms in the middle of the burst. The pace test refused the rest of
    the burst there and kept 2.00 of 3.00 s."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    clock.now = 103.0

    def _deliver():
        time.sleep(0.2)
        clock.now = 104.0
        for _ in range(10):
            callback(_block(), 1600, None, None)
        clock.now = 104.1  # preempted for one block length
        for _ in range(30):
            callback(_block(), 1600, None, None)

    frames, _waited = _stop_during_a_stall(capture, _deliver)

    assert 29 * 1600 <= frames <= 30 * 1600, f"{frames / 16000:.2f}s of 3.00 s kept"


def test_a_stall_after_a_permanent_loss_is_collected_up_to_the_stop(monkeypatch):
    """The settled loss moves the stop moment, not just the decision to
    wait: after five seconds lost for good and a steady second, a 2 s stall
    with the stop in it waits for those 2 s and ends there -- the stop
    moment is the audio owed minus the loss, not the audio owed."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, None)
    for index in range(61, 73):  # five seconds are gone for good, flagged
        clock.now = 100.0 + index / 10
        callback(_block(), 1600, None, _Overflow() if index == 61 else None)
    clock.now = 109.2  # the stop, 2 s into a stall

    def _deliver():
        time.sleep(0.2)
        clock.now = 110.0
        for _ in range(40):  # the stall's audio and more, back to back
            callback(_block(), 1600, None, None)

    frames, _waited = _stop_during_a_stall(capture, _deliver)

    assert 41 * 1600 <= frames <= 42 * 1600, f"{frames / 16000:.2f}s of 4.20 s kept"


def test_a_device_delivering_blocks_in_pairs_settles_a_permanent_loss(monkeypatch):
    """Review round 2 P4: some drivers deliver two blocks at once every two
    block lengths (gaps of ~0 and ~200 ms), which never looks like one
    block per block length. The pace is judged over ten gaps instead of
    one, so such a device settles a permanent loss like any other, and its
    stop neither waits nor keeps audio said after it."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    for index in range(1, 11):
        clock.now = 100.0 + 0.2 * ((index + 1) // 2)
        callback(_block(), 1600, None, None)
    for index in range(61, 73):  # five seconds are gone for good, flagged
        clock.now = 100.0 + 0.2 * ((index + 1) // 2)
        callback(_block(), 1600, None, _Overflow() if index == 61 else None)
    clock.now += 0.15

    started = time.perf_counter()
    wav_bytes = capture.stop()

    assert time.perf_counter() - started < 0.1
    assert _wav_frames(wav_bytes) == 22 * 1600


class _RunningStream(FakeInputStream):
    """PortAudio reports the stream active: starved, not dead."""

    active = True


def _running_capture(monkeypatch, clock: _Clock, **kwargs):
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _RunningStream)
    FakeInputStream.instances = []
    capture = AudioCapture(sample_rate=16000, channels=1, **kwargs)
    capture.start()
    return capture, FakeInputStream.instances[-1].kwargs["callback"]


def test_stop_waits_for_the_first_burst_of_a_starved_running_stream(monkeypatch):
    """Review F1: the callback thread is starved from the start, the user
    speaks 3.5 s and stops before the first block came. The watchdog keeps
    such a stream (PortAudio says it runs) for its hard limit, so zero
    blocks at the stop is a backlog, not a dead stream: the stop waits for
    the burst and keeps the 3.5 s up to the stop. Treating zero blocks as
    dead kept 0.00 s ("No audio captured", or a streaming "No speech
    detected" success)."""
    clock = _Clock()
    capture, callback = _running_capture(monkeypatch, clock)
    clock.now += 3.5

    def _burst():
        time.sleep(0.3)
        for _ in range(45):
            callback(_block(), 1600, None, None)

    burst = threading.Thread(target=_burst, daemon=True)
    burst.start()
    wav_bytes = capture.stop()
    burst.join(timeout=5)

    frames = _wav_frames(wav_bytes)
    assert frames >= int(3.5 * 16000) - 1600, f"only {frames / 16000:.2f}s kept"
    assert frames <= int(3.5 * 16000) + 1600, f"{frames / 16000:.2f}s kept"


def test_a_warm_stall_across_hotkey_and_stop_keeps_the_seconds_before_the_stop(
    monkeypatch,
):
    """Review F3: the warm stream's callback thread stalls a second before
    the hotkey and stays stalled past the stop. Its burst carries that
    second before the attach too, so a cutoff counted from the attach was
    reached a second early and the last second before the stop was refused
    (kept 4.0 of the 5.0 s after the attach). The pre-attach part -- the
    gap at attach -- counts towards the cutoff."""
    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _RunningStream)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    callback = FakeInputStream.instances[-1].kwargs["callback"]
    callback(_block(), 1600, None, None)  # the last block before the stall
    clock.now += 1.0
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()
    clock.now += 5.0  # the stop, still stalled

    def _burst():
        time.sleep(0.2)
        for _ in range(65):  # 1 s before the attach, 5 s after it, then later
            callback(_block(), 1600, None, None)

    burst = threading.Thread(target=_burst, daemon=True)
    burst.start()
    wav_bytes = capture.stop()
    burst.join(timeout=5)
    warm.close()

    frames = _wav_frames(wav_bytes)
    assert frames >= 59 * 1600, f"only {frames / 16000:.2f}s of 6.0 s kept"
    assert frames <= 61 * 1600, f"{frames / 16000:.2f}s kept"


def test_a_reopened_warm_stream_does_not_inherit_the_old_streams_silence(
    monkeypatch,
):
    """Review round 2 P3: the time of the warm stream's last callback
    outlived the stream. Reopened a minute later (a device change, an idle
    close) and attached before the new stream's first callback, the capture
    read a 60 s gap, counted 20 s of pre-attach audio (the buffer's length)
    towards the stop moment, and a stop during a stall then kept 20 s spoken
    after it."""
    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _RunningStream)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    callback = FakeInputStream.instances[-1].kwargs["callback"]
    callback(_block(), 1600, None, None)
    assert warm.close_if_idle() is True
    clock.now += 60.0
    assert warm.ensure_started() is True
    callback = FakeInputStream.instances[-1].kwargs["callback"]
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()
    clock.now += 3.0  # the stop, the new stream's callback thread stalled

    def _burst():
        time.sleep(0.2)
        for _ in range(60):
            callback(_block(), 1600, None, None)

    frames, _waited = _stop_during_a_stall(capture, _burst)
    warm.close()

    assert frames <= 31 * 1600, f"{frames / 16000:.2f}s kept of a 3.0 s recording"


def test_warm_attach_keeps_the_gap_before_a_callback_arriving_during_attach(
    monkeypatch,
):
    """A callback may begin the buffered burst just as attach returns."""
    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", _RunningStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started()
    callback = FakeInputStream.instances[0].kwargs["callback"]
    callback(_block(), 1600, None, None)
    clock.now += 4.0
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    original_attach = warm.attach_with_timing
    original_on_audio = capture._on_audio_for_generation
    consumer_called = threading.Event()
    first_block = threading.Thread(
        target=lambda: callback(_block(), 1600, None, None), daemon=True
    )

    def _notify_consumer(*args):
        consumer_called.set()
        original_on_audio(*args)

    def _attach_and_begin_burst(consumer, device_key):
        attachment = original_attach(consumer, device_key)
        first_block.start()
        assert consumer_called.wait(timeout=2)
        return attachment

    monkeypatch.setattr(capture, "_on_audio_for_generation", _notify_consumer)
    monkeypatch.setattr(warm, "attach_with_timing", _attach_and_begin_burst)

    def _resume_burst():
        time.sleep(0.2)
        for _ in range(60):
            callback(_block(), 1600, None, None)

    try:
        capture.start()
        first_block.join(timeout=2)
        assert capture.callback_count == 1
        clock.now += 1.0
        frames, _waited = _stop_during_a_stall(capture, _resume_burst)
        assert 49 * 1600 <= frames <= 51 * 1600, f"{frames / 16000:.2f}s kept"
    finally:
        if first_block.ident is not None:
            first_block.join(timeout=2)
        capture.stop(drain=False)
        warm.close()


@pytest.mark.parametrize(
    ("stream_class", "elapsed_s"),
    [(FakeInputStream, 3.0), (_StoppedStream, 3.0), (_RunningStream, 12.5)],
    ids=["cannot say", "reported stopped", "past the watchdog's hard limit"],
)
def test_stop_does_not_wait_for_a_dead_stream(monkeypatch, stream_class, elapsed_s):
    """Zero blocks wait only for a stream PortAudio says runs, and only within
    the first-callback watchdog's hard limit -- past it the watchdog calls
    the stream dead, and its abort stops exactly such a capture."""
    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", stream_class)
    capture = AudioCapture(sample_rate=16000, channels=1)
    capture.start()
    clock.now += elapsed_s

    started = time.perf_counter()
    assert capture.stop() == b""
    assert time.perf_counter() - started < 0.1


def test_stop_logs_what_a_starved_callback_looked_like(monkeypatch, caplog):
    """One line per recording lets dictation.log tell a starved callback
    from a silent user: first-callback delay, the longest gap, overflow
    flags, captured audio against wall-clock time, and how much audio had
    arrived 1, 2 and 3 s in. The per-block status warning is written once
    per recording -- it runs on the PortAudio thread, and a log write per
    block slows exactly the thread that is already behind."""
    monkeypatch.setattr(audio_capture_module, "AUDIO_STOP_DRAIN_MAX_S", 0.05)
    clock = _Clock()
    logger = logging.getLogger("test.audio_capture.stats")
    with caplog.at_level(logging.INFO, logger=logger.name):
        capture, callback = _cold_capture(monkeypatch, clock, logger=logger)
        clock.now += 0.1
        callback(_block(), 1600, None, None)
        clock.now += 0.1
        callback(_block(), 1600, None, None)
        clock.now += 3.0  # stalled
        callback(_block(), 1600, None, _Overflow())
        callback(_block(), 1600, None, _Overflow())
        clock.now += 0.1
        capture.stop()

    stats = [r for r in caplog.records if "audio_capture_stats" in r.getMessage()]
    assert len(stats) == 1
    line = stats[0].getMessage()
    assert stats[0].levelno == logging.WARNING
    for part in (
        "warm=False",
        "first_callback_ms=100",
        "callbacks=4",
        "audio_s=0.40",
        "wall_s=3.30",
        "max_gap_ms=3000",
        "overflows=2",
        "audio_by_1s_2s_3s=0.20/0.20/0.20",
    ):
        assert part in line, f"{part!r} missing from {line!r}"
    assert caplog.text.count("Audio stream status") == 1


def test_a_healthy_recording_logs_its_stats_at_info(monkeypatch, caplog):
    clock = _Clock()
    logger = logging.getLogger("test.audio_capture.stats_ok")
    with caplog.at_level(logging.INFO, logger=logger.name):
        capture, callback = _cold_capture(monkeypatch, clock, logger=logger)
        for index in range(1, 16):
            # Assigned, not accumulated: ten additions of 0.1 stop short of 1.0.
            clock.now = 100.0 + index / 10
            callback(_block(), 1600, None, None)
        capture.stop()

    stats = [r for r in caplog.records if "audio_capture_stats" in r.getMessage()]
    assert len(stats) == 1 and stats[0].levelno == logging.INFO
    assert "audio_by_1s_2s_3s=0.90/-/-" in stats[0].getMessage()


def test_a_warm_attach_logs_how_long_the_stream_had_been_silent(monkeypatch, caplog):
    """A warm stream whose callback thread is stalled when the hotkey comes
    delivers the seconds before the attach in the first burst -- they are
    kept (they may hold words spoken while the overlay said "Starting"),
    and the gap at attach goes to the log so the case can be recognised."""
    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    FakeInputStream.instances = []
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    callback = FakeInputStream.instances[-1].kwargs["callback"]
    callback(_block(), 1600, None, None)
    clock.now += 4.0
    logger = logging.getLogger("test.audio_capture.attach")
    capture = AudioCapture(
        sample_rate=16000, channels=1, warm_stream=warm, logger=logger
    )
    with caplog.at_level(logging.INFO, logger=logger.name):
        capture.start()
        clock.now += 0.1
        for _ in range(42):
            callback(_block(), 1600, None, None)
        wav_bytes = capture.stop()
    warm.close()

    assert _wav_frames(wav_bytes) == 42 * 1600
    assert "warm_attach_gap_ms=4000" in caplog.text
    # Review round 3 F5: the deficit counts the pre-attach audio the burst
    # carried (0.1 s wall + 4.0 s before the attach - 4.2 s received).
    assert "deficit_s=-0.10" in caplog.text


def test_the_stats_give_the_level_of_each_of_the_first_three_seconds(
    monkeypatch, caplog
):
    """Owner report 2026-10-23 (slow work laptop, warm stream): "my voice only
    starts about 2 s into the saved recording". The stats could not say
    whether those seconds arrived quiet (the microphone delivered audio, but
    no voice) or did not arrive at all (`audio_s` against `wall_s` says
    that). The level of each of the first three seconds of the recording
    tells the first case apart without the WAV; "zero" marks a second of
    nothing but digital zeros, which a driver inserts and a microphone never
    produces."""
    clock = _Clock()
    logger = logging.getLogger("test.audio_capture.level")
    with caplog.at_level(logging.INFO, logger=logger.name):
        capture, callback = _cold_capture(monkeypatch, clock, logger=logger)
        for index in range(1, 26):
            clock.now = 100.0 + index / 10
            # 1 s of digital zeros, 1 s at -60 dBFS, then 0.5 s at -20 dBFS.
            value = 0.0 if index <= 10 else (0.001 if index <= 20 else 0.1)
            callback(_block(value=value), 1600, None, None)
        capture.stop()

    stats = [r for r in caplog.records if "audio_capture_stats" in r.getMessage()]
    assert len(stats) == 1
    assert "level_dbfs_by_second=zero/-60/-20" in stats[0].getMessage()


def test_the_level_of_a_second_the_recording_did_not_reach_is_a_dash(
    monkeypatch, caplog
):
    clock = _Clock()
    logger = logging.getLogger("test.audio_capture.level_short")
    with caplog.at_level(logging.INFO, logger=logger.name):
        capture, callback = _cold_capture(monkeypatch, clock, logger=logger)
        for index in range(1, 6):
            clock.now = 100.0 + index / 10
            callback(_block(value=0.01), 1600, None, None)
        capture.stop()

    assert "level_dbfs_by_second=-40/-/-" in caplog.text


def test_the_first_block_of_each_capture_is_announced_once(monkeypatch):
    """The overlay invites speech only once the microphone has delivered
    (2026-10-23), and the controller learns of the first block through this
    callback. Once per capture, also across a restart, and never for a block
    of a capture already stopped."""
    clock = _Clock()
    announced: list[int] = []
    capture, callback = _cold_capture(
        monkeypatch, clock, first_audio_callback=lambda: announced.append(1)
    )

    callback(_block(), 1600, None, None)
    callback(_block(), 1600, None, None)
    assert announced == [1]
    capture.stop()

    capture.start()
    restarted = FakeInputStream.instances[-1].kwargs["callback"]
    restarted(_block(), 1600, None, None)
    assert announced == [1, 1]
    capture.stop()

    # Stopped before any block: a late one is not this recording's first.
    capture.start()
    silent = FakeInputStream.instances[-1].kwargs["callback"]
    capture.stop()
    silent(_block(), 1600, None, None)
    assert announced == [1, 1]


def test_a_non_finite_sample_does_not_break_the_stop(monkeypatch, caplog):
    """Review 2026-10-23 (P3): a NaN or inf from a driver made the level of
    its second NaN, `round` raised inside `stop()`, and the recording never
    reached the controller (a warm stream kept the dead capture attached)."""
    clock = _Clock()
    logger = logging.getLogger("test.audio_capture.level_nan")
    with caplog.at_level(logging.INFO, logger=logger.name):
        capture, callback = _cold_capture(monkeypatch, clock, logger=logger)
        clock.now += 0.1
        callback(_block(value=float("nan")), 1600, None, None)
        clock.now += 0.1
        callback(_block(), 1600, None, None)
        # Casting a NaN to int16 is undefined; numpy says so with a warning.
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            wav_bytes = capture.stop()

    assert _wav_frames(wav_bytes) == 2 * 1600
    assert "level_dbfs_by_second=invalid/-/-" in caplog.text
    # And the NaN block is silence in the WAV.
    with wave.open(BytesIO(wav_bytes), "rb") as wav_file:
        samples = np.frombuffer(wav_file.readframes(1600), dtype=np.int16)
    assert not samples.any()


def test_a_cold_capture_delivers_audio_only_once_a_block_came(monkeypatch):
    """`start()` returning is no proof: on HomeBase the first block of a cold
    stream came 103-175 ms later, and a device that starts late, or a
    callback thread that is starved, sends nothing for seconds."""
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)

    assert capture.is_delivering_audio is False
    callback(_block(), 1600, None, None)
    assert capture.is_delivering_audio is True
    capture.stop()


@pytest.mark.parametrize(
    ("silent_s", "delivering"),
    [(0.05, True), (0.25, True), (1.0, False)],
    ids=["delivering", "one block late", "stalled"],
)
def test_a_warm_capture_delivers_audio_if_its_stream_just_called_back(
    monkeypatch, silent_s, delivering
):
    """A warm stream that called back within 2.5 block lengths before the
    attach is delivering: its next block is this recording's. One silent
    for longer is stalled, or dead, until a block comes."""
    clock = _Clock()
    monkeypatch.setattr(audio_capture_module, "_clock", clock)
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    callback = FakeInputStream.instances[-1].kwargs["callback"]
    callback(_block(), 1600, None, None)
    clock.now += silent_s
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()

    assert capture.is_delivering_audio is delivering
    callback(_block(), 1600, None, None)
    assert capture.is_delivering_audio is True
    capture.stop()
    warm.close()


def test_a_warm_stream_that_never_called_back_is_not_delivering(monkeypatch):
    monkeypatch.setattr("stt_app.audio_capture.sd.InputStream", FakeInputStream)
    warm = WarmMicrophoneStream(sample_rate=16000, channels=1)
    assert warm.ensure_started() is True
    capture = AudioCapture(sample_rate=16000, channels=1, warm_stream=warm)
    capture.start()

    assert capture.is_delivering_audio is False
    capture.stop()
    warm.close()


def test_the_first_block_announcement_runs_outside_the_capture_lock(monkeypatch):
    """The controller's slot reads `is_delivering_audio`, which takes the
    capture's lock; a slot run directly from the announcement (a signal
    emitted on the receiver's own thread) deadlocked when it was made
    under that lock."""
    clock = _Clock()
    seen: list[bool] = []
    holder: dict = {}
    capture, callback = _cold_capture(
        monkeypatch,
        clock,
        first_audio_callback=lambda: seen.append(holder["capture"].is_delivering_audio),
    )
    holder["capture"] = capture
    worker = threading.Thread(
        target=callback, args=(_block(), 1600, None, None), daemon=True
    )
    worker.start()
    worker.join(timeout=2.0)

    assert not worker.is_alive(), "the announcement deadlocked on the capture lock"
    assert seen == [True]
    capture.stop()


# ---------------------------------------------------------------------------
# Capture health mid-recording (2026-11-24): a stream that stops calling back,
# and one that delivers digital silence only. The controller's health poll
# reads `AudioCapture.health()`.
# ---------------------------------------------------------------------------


def test_health_reports_how_long_a_stream_has_been_silent_since_its_last_block(
    monkeypatch,
):
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    assert capture.health().silent_s is None, "the start is the watchdog's phase"

    for _ in range(5):
        clock.now += 0.1
        callback(_block(), 1600, None, None)
    assert capture.health().silent_s == pytest.approx(0.0)

    # The device is unplugged: no callback comes any more.
    clock.now += 7.5
    assert capture.health().silent_s == pytest.approx(7.5)
    capture.stop(drain=False)


def test_health_counts_consecutive_digital_silence(monkeypatch):
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)

    # A muted endpoint as the owner's log shows it: about -97 dBFS.
    for _ in range(20):
        clock.now += 0.1
        callback(_block(value=1.4e-5), 1600, None, None)
    assert capture.health().no_signal_s == pytest.approx(2.0)

    clock.now += 0.1
    callback(_block(value=AUDIO_NO_SIGNAL_LEVEL * 2), 1600, None, None)
    assert capture.health().no_signal_s == 0.0
    assert capture.health().signal_seen
    # Exact zeros after sound (a dead endpoint after an output-device change,
    # or a headset's noise gate) count again from the last block with signal.
    for _ in range(30):
        clock.now += 0.1
        callback(_block(value=0.0), 1600, None, None)
    assert capture.health().no_signal_s == pytest.approx(3.0)
    assert capture.health().signal_seen
    clock.now += 0.1
    callback(_block(value=AUDIO_NO_SIGNAL_LEVEL * 2), 1600, None, None)
    assert capture.health().no_signal_s == 0.0
    capture.stop(drain=False)


@pytest.mark.parametrize("invalid", [np.nan, np.inf, -np.inf])
def test_invalid_samples_do_not_mask_digital_silence(monkeypatch, invalid):
    clock = _Clock()
    streamed = []
    vad = EnergyVad(energy_threshold=AUDIO_NO_SIGNAL_LEVEL, min_speech_ms=100)
    capture, callback = _cold_capture(
        monkeypatch, clock, vad=vad, chunk_callback=streamed.append
    )
    silence = _block(value=0.0)
    silence[0, 0] = invalid

    for _ in range(20):
        clock.now += 0.1
        callback(silence, 1600, None, None)

    assert not capture.health().signal_seen
    assert capture.health().no_signal_s == pytest.approx(2.0)
    assert not vad.has_detected_speech
    assert all(chunk == bytes(3200) for chunk in streamed)
    signal = _block(value=AUDIO_NO_SIGNAL_LEVEL * 2)
    signal[0, 0] = invalid
    clock.now += 0.1
    callback(signal, 1600, None, None)
    assert capture.health().signal_seen
    assert capture.health().no_signal_s == 0.0
    assert vad.has_detected_speech
    with wave.open(BytesIO(capture.stop(drain=False)), "rb") as recording:
        assert recording.readframes(20 * 1600) == bytes(20 * 3200)


def test_a_quiet_room_is_signal(monkeypatch):
    # The owner's quietest live recording: loudest 100 ms 0.0009; room tone
    # in the silence gate's measurements went down to 0.0006.
    clock = _Clock()
    capture, callback = _cold_capture(monkeypatch, clock)
    rng = np.random.default_rng(0)
    noise = (rng.standard_normal((1600, 1)) * 0.0006).astype(np.float32)

    clock.now += 0.1
    callback(noise, 1600, None, None)

    assert capture.health().no_signal_s == 0.0
    capture.stop(drain=False)
