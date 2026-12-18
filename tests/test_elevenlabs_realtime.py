"""ElevenLabs realtime streaming (Scribe v3 Live) against a fake WebSocket.

The wire format is the documented one (docs/agents/remote-providers.md,
"ElevenLabs realtime streaming"); nothing here has run against the live service.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
import urllib.parse
from types import SimpleNamespace

import pytest

from stt_app.transcriber import elevenlabs_realtime
from stt_app.transcriber.base import IncompleteStreamError, TranscriptionError
from stt_app.transcriber.elevenlabs_provider import ElevenLabsTranscriber

KEY = "xi-secret-0123456789abcdef"


class _FakeSocket:
    """A WebSocketApp stand-in; `script` decides what the server says."""

    instances: list[_FakeSocket] = []
    on_run = None  # called with the socket when run_forever starts
    on_commit = None  # called with the socket when the final commit arrives
    on_chunk = None

    def __init__(self, url, header, on_open, on_message, on_error, on_close):
        self.url, self.header = url, header
        self.on_message, self.on_error, self.on_close = on_message, on_error, on_close
        self.sent: list[dict] = []
        self.closed = False
        _FakeSocket.instances.append(self)

    def run_forever(self):
        if _FakeSocket.on_run is not None:
            _FakeSocket.on_run(self)

    def send(self, text):
        message = json.loads(text)
        self.sent.append(message)
        if message["commit"] and not message["audio_base_64"]:
            if _FakeSocket.on_commit is not None:
                _FakeSocket.on_commit(self)
        elif _FakeSocket.on_chunk is not None:
            _FakeSocket.on_chunk(self)

    def close(self):
        if not self.closed:
            self.closed = True
            self.on_close(self, 1000, "bye")

    def say(self, **fields):
        self.on_message(self, json.dumps(fields))

    def server_closes(self, code, reason=""):
        """What websocket-client 1.9.2 does for a close frame of the server:
        `on_error` first, with an exception whose `status_code` is the close
        code, then `on_close` (`_app.py`, `closed()` and `handleDisconnect`)."""
        error = ConnectionError(f"Connection closed (code {code}): {reason}")
        error.status_code = code
        self.on_error(self, error)
        self.on_close(self, code, reason)


class _FakeModule:
    WebSocketApp = _FakeSocket


@pytest.fixture(autouse=True)
def _fresh_fake():
    _FakeSocket.instances = []
    _FakeSocket.on_run = _FakeSocket.on_commit = _FakeSocket.on_chunk = None
    _FakeSocket.on_run = staticmethod(lambda ws: ws.say(message_type="session_started"))
    yield


def _transcriber(language="auto", key=KEY):
    t = ElevenLabsTranscriber(api_key=key, language_mode=language)
    t._get_websocket_module = lambda: _FakeModule
    return t


def _wait_for(condition, timeout_s=2.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met")


def _params(ws):
    return urllib.parse.parse_qs(urllib.parse.urlparse(ws.url).query)


def test_the_key_goes_in_a_header_and_the_url_names_the_live_model():
    t = _transcriber(language="de")
    t.start_stream()
    ws = _FakeSocket.instances[-1]
    ws.sock = SimpleNamespace(connect=lambda *_: None)
    assert f"xi-api-key: {KEY}" in ws.header()
    assert KEY not in ws.url
    assert ws.url.startswith("wss://api.elevenlabs.io/v1/speech-to-text/realtime?")
    params = _params(ws)
    assert params["model_id"] == ["scribe_v3_live"]
    assert params["audio_format"] == ["pcm_16000"]
    assert params["commit_strategy"] == ["vad"]
    assert params["language_code"] == ["deu"]
    t.abort_stream()


def test_auto_sends_no_language_code():
    t = _transcriber()
    t.start_stream()
    assert "language_code" not in _params(_FakeSocket.instances[-1])
    t.abort_stream()


def test_a_partial_then_a_committed_transcript_reach_the_callback_in_order():
    t = _transcriber()
    seen: list[str] = []
    t.start_stream(on_partial=seen.append)
    ws = _FakeSocket.instances[-1]
    ws.say(message_type="partial_transcript", text="hello wor")
    ws.say(message_type="partial_transcript", text="hello world")
    ws.say(message_type="committed_transcript", text="hello world.")
    ws.say(message_type="partial_transcript", text="how are")
    assert seen == ["hello wor", "hello world", "hello world.", "hello world. how are"]
    t.abort_stream()


def test_audio_is_sent_as_base64_pcm_chunks_in_order():
    t = _transcriber()
    t.start_stream()
    ws = _FakeSocket.instances[-1]
    t.push_audio_chunk(b"\x01\x02" * 8)
    t.push_audio_chunk(b"\x03\x04" * 8)
    _wait_for(lambda: len(ws.sent) == 2)
    assert [base64.b64decode(m["audio_base_64"]) for m in ws.sent] == [
        b"\x01\x02" * 8,
        b"\x03\x04" * 8,
    ]
    assert all(
        m["message_type"] == "input_audio_chunk" and not m["commit"] for m in ws.sent
    )
    assert all(m["sample_rate"] == 16000 for m in ws.sent)
    t.abort_stream()


def test_stop_sends_the_audio_then_the_final_commit_and_returns_the_last_segment():
    t = _transcriber()
    seen: list[str] = []
    t.start_stream(on_partial=seen.append)
    ws = _FakeSocket.instances[-1]
    _FakeSocket.on_commit = lambda sock: sock.say(
        message_type="committed_transcript", text="the end"
    )
    ws.say(message_type="committed_transcript", text="first part")
    ws.say(message_type="partial_transcript", text="the en")
    t.push_audio_chunk(b"\x00\x00" * 8)

    assert t.stop_stream() == "first part the end"
    assert ws.sent[0]["audio_base_64"] and not ws.sent[0]["commit"]
    assert ws.sent[-1] == {
        "message_type": "input_audio_chunk",
        "audio_base_64": "",
        "commit": True,
        "sample_rate": 16000,
    }
    assert ws.closed
    with pytest.raises(TranscriptionError, match="not active"):
        t.push_audio_chunk(b"\x00\x00")


def test_stop_does_not_wait_forever_for_the_final_segment(monkeypatch):
    monkeypatch.setattr(elevenlabs_realtime, "_FINAL_COMMIT_WAIT_S", 0.2)
    t = _transcriber()
    t.start_stream()
    ws = _FakeSocket.instances[-1]
    ws.say(message_type="partial_transcript", text="unfinished words")
    started = time.monotonic()
    with pytest.raises(IncompleteStreamError, match="final commit") as raised:
        t.stop_stream()
    assert raised.value.partial_text == "unfinished words"
    assert time.monotonic() - started < 2.0


def test_an_insufficient_audio_answer_to_the_final_commit_is_not_an_error():
    t = _transcriber()
    t.start_stream()
    ws = _FakeSocket.instances[-1]
    ws.say(message_type="committed_transcript", text="all said")
    _FakeSocket.on_commit = lambda sock: sock.say(
        message_type="insufficient_audio_activity", error="not enough speech"
    )
    assert t.stop_stream() == "all said"


def test_a_final_answer_just_before_the_deadline_succeeds(monkeypatch):
    monkeypatch.setattr(elevenlabs_realtime, "_FINAL_COMMIT_WAIT_S", 0.1)
    t = _transcriber()
    t.start_stream()
    _FakeSocket.on_commit = lambda sock: sock.say(
        message_type="committed_transcript", text="the end"
    )

    assert t.stop_stream() == "the end"


def test_a_throttled_final_commit_preserves_the_partial_text():
    t = _transcriber()
    t.start_stream()
    ws = _FakeSocket.instances[-1]
    ws.say(message_type="partial_transcript", text="already received")
    _FakeSocket.on_commit = lambda sock: sock.say(
        message_type="commit_throttled", error="try again"
    )

    with pytest.raises(
        IncompleteStreamError, match="throttled the final commit"
    ) as raised:
        t.stop_stream()
    assert raised.value.partial_text == "already received"


def test_a_handshake_the_server_refuses_is_a_readable_error():
    class Refused(Exception):
        status_code = 401

    _FakeSocket.on_run = staticmethod(
        lambda ws: ws.on_error(ws, Refused("Handshake status 401"))
    )
    t = _transcriber()
    with pytest.raises(TranscriptionError, match="authentication failed"):
        t.start_stream()
    # The session is released: a retry is not refused as "already active".
    _FakeSocket.on_run = staticmethod(lambda ws: ws.say(message_type="session_started"))
    t.start_stream()
    t.abort_stream()


def test_a_server_that_never_sends_session_started_is_an_error(monkeypatch):
    monkeypatch.setattr(elevenlabs_realtime, "_CONNECT_TIMEOUT_S", 0.1)
    _FakeSocket.on_run = staticmethod(lambda ws: None)
    t = _transcriber()
    with pytest.raises(TranscriptionError, match="session_started"):
        t.start_stream()
    assert _FakeSocket.instances[-1].closed


def test_a_server_that_closes_during_the_handshake_is_an_error():
    _FakeSocket.on_run = staticmethod(lambda ws: ws.server_closes(1008, "policy"))
    t = _transcriber()
    with pytest.raises(TranscriptionError, match=r"closed by the service \(code 1008"):
        t.start_stream()


@pytest.mark.parametrize(
    ("message_type", "expected"),
    [
        ("quota_exceeded", "quota exceeded"),
        ("session_time_limit_exceeded", "maximum session time"),
        ("rate_limited", "rate limit"),
        ("auth_error", "authentication failed"),
    ],
)
def test_a_server_error_message_reaches_on_error_once_with_a_sentence(
    message_type, expected
):
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    ws = _FakeSocket.instances[-1]
    ws.say(message_type=message_type, error="details")
    ws.say(message_type="error", error="second")
    assert len(errors) == 1 and expected in errors[0]
    ws.say(message_type="committed_transcript", text="kept")
    with pytest.raises(IncompleteStreamError, match=expected) as raised:
        t.stop_stream()
    assert raised.value.partial_text == "kept"


def test_a_failed_session_without_text_raises_at_stop():
    t = _transcriber()
    t.start_stream(on_error=lambda _m: None)
    _FakeSocket.instances[-1].say(message_type="quota_exceeded", error="x")
    with pytest.raises(TranscriptionError, match="quota exceeded"):
        t.stop_stream()


def test_a_transcript_message_without_text_is_an_error_not_pasted_text():
    t = _transcriber()
    errors: list[str] = []
    seen: list[str] = []
    t.start_stream(on_partial=seen.append, on_error=errors.append)
    _FakeSocket.instances[-1].say(message_type="partial_transcript", text=None)
    assert seen == [] and "without text" in errors[0]
    t.abort_stream()


def test_a_socket_closed_mid_stream_is_reported_and_keeps_the_text():
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    ws = _FakeSocket.instances[-1]
    ws.say(message_type="committed_transcript", text="already said")
    ws.server_closes(1011, "internal")
    assert len(errors) == 1
    assert "closed by the service (code 1011)" in errors[0]
    assert "HTTP" not in errors[0]
    with pytest.raises(IncompleteStreamError, match="code 1011") as raised:
        t.stop_stream()
    assert raised.value.partial_text == "already said"


def test_a_stop_before_the_handshake_finished_leaves_no_orphan_session():
    gate = threading.Event()
    _FakeSocket.on_run = staticmethod(
        lambda ws: (gate.wait(2.0), ws.say(message_type="session_started"))
    )
    t = _transcriber()
    outcome: list[BaseException] = []

    def connect():
        try:
            t.start_stream()
        except BaseException as exc:
            outcome.append(exc)

    worker = threading.Thread(target=connect)
    worker.start()
    _wait_for(lambda: _FakeSocket.instances)
    with pytest.raises(TranscriptionError, match="not active"):
        t.stop_stream()
    gate.set()
    worker.join(timeout=3.0)
    assert outcome and "stopped while connecting" in str(outcome[0])
    assert _FakeSocket.instances[-1].closed
    t.start_stream()  # not refused as "already active"
    t.abort_stream()


def test_abort_closes_the_socket_and_drops_the_text():
    t = _transcriber()
    t.start_stream()
    ws = _FakeSocket.instances[-1]
    t.abort_stream()
    assert ws.closed
    t.abort_stream()  # idempotent


def test_a_second_start_is_refused_while_a_session_runs():
    t = _transcriber()
    t.start_stream()
    with pytest.raises(TranscriptionError, match="already active"):
        t.start_stream()
    t.abort_stream()


def test_the_sender_keeps_a_quiet_session_open_with_silence(monkeypatch):
    monkeypatch.setattr(elevenlabs_realtime, "_KEEPALIVE_S", 0.05)
    t = _transcriber()
    t.start_stream()
    ws = _FakeSocket.instances[-1]
    _wait_for(lambda: ws.sent)
    first = ws.sent[0]
    assert set(base64.b64decode(first["audio_base_64"])) == {0}
    assert not first["commit"]
    t.abort_stream()


def test_a_microphone_that_stops_for_good_ends_the_stream_with_a_sentence(monkeypatch):
    monkeypatch.setattr(elevenlabs_realtime, "_KEEPALIVE_S", 0.02)
    monkeypatch.setattr(elevenlabs_realtime, "_MAX_GAP_S", 0.05)
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    _wait_for(lambda: errors)
    assert "no audio" in errors[0]
    t.abort_stream()


def test_a_send_that_fails_reports_once_without_the_key(caplog):
    caplog.set_level(logging.DEBUG)
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    ws = _FakeSocket.instances[-1]

    def broken(_text):
        raise ConnectionError(f"refused for key {KEY}")

    ws.send = broken
    t.push_audio_chunk(b"\x00\x00" * 8)
    _wait_for(lambda: errors)
    assert KEY not in errors[0] and KEY not in caplog.text
    t.abort_stream()


def test_an_audio_queue_that_is_full_fails_the_push_without_blocking(monkeypatch):
    monkeypatch.setattr(elevenlabs_realtime, "_QUEUE_MAX_CHUNKS", 1)
    gate = threading.Event()
    _FakeSocket.on_chunk = staticmethod(lambda _ws: gate.wait(2.0))
    t = _transcriber()
    t.start_stream()
    # `_QUEUE_MAX_CHUNKS` is read when the session is created, above.
    with pytest.raises(TranscriptionError, match="queue is full"):
        for _ in range(50):
            t.push_audio_chunk(b"\x00\x00" * 8)
    gate.set()
    t.abort_stream()


def test_a_late_vad_commit_before_the_answer_does_not_cut_off_the_last_words():
    t = _transcriber()
    t.start_stream()

    def answer(sock):
        def later():
            sock.say(message_type="committed_transcript", text="first segment")
            time.sleep(0.2)
            sock.say(message_type="committed_transcript", text="last words")

        threading.Thread(target=later, daemon=True).start()

    _FakeSocket.on_commit = staticmethod(answer)
    t.push_audio_chunk(b"\x00\x00" * 8)
    assert t.stop_stream() == "first segment last words"


def test_an_answer_with_nothing_after_it_ends_the_stop_after_the_quiet_gap():
    t = _transcriber()
    t.start_stream()
    _FakeSocket.on_commit = staticmethod(
        lambda sock: sock.say(message_type="committed_transcript", text="done")
    )
    started = time.monotonic()
    assert t.stop_stream() == "done"
    assert time.monotonic() - started < 1.5


def test_a_partial_after_the_first_commit_keeps_the_wait_open_until_its_commit():
    t = _transcriber()
    t.start_stream()

    def answer(sock):
        def later():
            sock.say(message_type="committed_transcript", text="one")
            time.sleep(0.1)
            sock.say(message_type="partial_transcript", text="tw")
            time.sleep(0.6)  # longer than the quiet gap: a partial is pending
            sock.say(message_type="committed_transcript", text="two")

        threading.Thread(target=later, daemon=True).start()

    _FakeSocket.on_commit = staticmethod(answer)
    assert t.stop_stream() == "one two"


def test_a_server_close_before_the_commit_answer_ends_the_wait_at_once():
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    _FakeSocket.on_commit = staticmethod(lambda sock: sock.server_closes(1000, "bye"))
    started = time.monotonic()
    with pytest.raises(TranscriptionError, match="final commit"):
        t.stop_stream()
    assert time.monotonic() - started < 1.0
    assert errors == []


def test_a_close_that_only_calls_on_close_during_stop_ends_the_wait_at_once():
    t = _transcriber()
    t.start_stream()
    _FakeSocket.on_commit = staticmethod(lambda sock: sock.on_close(sock, 1000, "done"))
    started = time.monotonic()
    with pytest.raises(TranscriptionError, match="final commit"):
        t.stop_stream()
    assert time.monotonic() - started < 1.0


def test_audio_not_sent_before_the_stop_is_logged_when_text_is_returned(
    monkeypatch, caplog
):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(elevenlabs_realtime, "_DRAIN_TIMEOUT_S", 0.2)
    _FakeSocket.on_chunk = staticmethod(lambda _ws: time.sleep(0.15))
    t = _transcriber()
    t.start_stream()
    _FakeSocket.instances[-1].say(message_type="committed_transcript", text="early")
    for _ in range(10):
        t.push_audio_chunk(b"\x01\x00" * 8)
    with pytest.raises(IncompleteStreamError, match="queued audio") as raised:
        t.stop_stream()
    assert raised.value.partial_text == "early"
    assert "could not be sent before the stop" in caplog.text


def _reset_then_close(sock):
    sock.on_error(sock, ConnectionResetError("connection reset by peer"))
    sock.on_close(sock, None, None)


def test_a_connection_reset_during_the_final_wait_without_text_raises():
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    _FakeSocket.on_commit = staticmethod(_reset_then_close)
    with pytest.raises(TranscriptionError, match="connection reset"):
        t.stop_stream()
    assert errors == []  # the stop reports it, not on_error


def test_a_connection_reset_during_the_final_wait_with_text_returns_it_and_warns(
    caplog,
):
    caplog.set_level(logging.WARNING)
    t = _transcriber()
    t.start_stream(on_error=lambda _m: None)
    _FakeSocket.instances[-1].say(message_type="committed_transcript", text="said")
    _FakeSocket.on_commit = staticmethod(_reset_then_close)
    with pytest.raises(IncompleteStreamError, match="connection reset") as raised:
        t.stop_stream()
    assert raised.value.partial_text == "said"
    assert "last words may be missing" in caplog.text


def test_a_normal_server_close_after_a_silent_commit_answer_returns_empty():
    t = _transcriber()
    t.start_stream()

    def silent_commit(sock):
        sock.say(message_type="insufficient_audio_activity", error="silence")
        sock.server_closes(1001, "away")

    _FakeSocket.on_commit = staticmethod(silent_commit)
    assert t.stop_stream() == ""


def test_an_abnormal_server_close_during_the_final_wait_without_text_raises():
    t = _transcriber()
    t.start_stream()
    _FakeSocket.on_commit = staticmethod(
        lambda sock: sock.server_closes(1011, "internal")
    )
    with pytest.raises(TranscriptionError, match=r"closed by the service \(code 1011"):
        t.stop_stream()


def _say_then_close_without_error(sock):
    sock.say(message_type="committed_transcript", text="hi")
    sock.on_close(sock, 1011, "boom")


def test_an_abnormal_close_without_a_preceding_error_warns_when_text_is_returned(
    caplog,
):
    caplog.set_level(logging.WARNING)
    t = _transcriber()
    t.start_stream()
    _FakeSocket.on_commit = staticmethod(_say_then_close_without_error)
    with pytest.raises(IncompleteStreamError, match="code 1011") as raised:
        t.stop_stream()
    assert raised.value.partial_text == "hi"
    assert "last words may be missing" in caplog.text


def test_a_close_without_a_reason_prints_no_empty_detail():
    t = _transcriber()
    t.start_stream()
    _FakeSocket.on_commit = staticmethod(lambda sock: sock.on_close(sock, 1011, None))
    with pytest.raises(TranscriptionError) as raised:
        t.stop_stream()
    assert "(code 1011)" in str(raised.value)


def test_a_close_frame_error_keeps_the_servers_reason_in_the_sentence():
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    ws = _FakeSocket.instances[-1]
    error = ConnectionError("Connection closed (code 1011): too busy")
    error.status_code, error.reason = 1011, "too busy"
    ws.on_error(ws, error)
    assert "code 1011: too busy" in errors[0]
    t.abort_stream()


def test_an_error_delivered_after_our_own_close_began_is_ignored():
    t = _transcriber()
    t.start_stream(on_error=lambda _m: None)
    session = t._stream_session
    ws = _FakeSocket.instances[-1]
    _FakeSocket.on_commit = staticmethod(
        lambda sock: sock.say(message_type="committed_transcript", text="done")
    )
    original_close = ws.close

    def close_with_late_noise():
        original_close()
        ws.on_error(ws, ConnectionResetError("late reset"))
        ws.on_close(ws, 1006, "late")

    ws.close = close_with_late_noise
    assert t.stop_stream() == "done"
    assert session._error is None


def test_abort_ignores_everything_after_it():
    t = _transcriber()
    errors: list[str] = []
    t.start_stream(on_error=errors.append)
    session = t._stream_session
    ws = _FakeSocket.instances[-1]
    t.abort_stream()
    ws.on_error(ws, ConnectionResetError("after abort"))
    ws.on_close(ws, 1011, "after abort")
    assert errors == [] and session._error is None


def test_quit_drops_queued_audio_and_cannot_report_it_as_drained():
    from stt_app.transcriber.base import request_transcription_shutdown

    transcriber = _transcriber()
    entered = threading.Event()
    release = threading.Event()

    def block_first_send(_socket):
        entered.set()
        assert release.wait(2)

    _FakeSocket.on_chunk = staticmethod(block_first_send)
    transcriber.start_stream()
    socket = _FakeSocket.instances[-1]
    sender = transcriber._stream_session._sender
    socket.say(message_type="committed_transcript", text="first text")
    _FakeSocket.on_commit = lambda ws: ws.say(
        message_type="committed_transcript", text="clean stop"
    )
    try:
        transcriber.push_audio_chunk(b"first frame")
        assert entered.wait(2)
        transcriber.push_audio_chunk(b"second frame")
        request_transcription_shutdown()
        release.set()
        sender.join(timeout=1)
        assert [base64.b64decode(item["audio_base_64"]) for item in socket.sent] == [
            b"first frame"
        ]
        assert not sender.is_alive()
        with pytest.raises(IncompleteStreamError) as stopped:
            transcriber.stop_stream()
        assert stopped.value.partial_text == "first text"
        assert not any(item["commit"] for item in socket.sent)
    finally:
        release.set()
        transcriber.abort_stream()


@pytest.mark.parametrize("quit_during_drain", [False, True])
def test_quit_saves_already_ready_stream_text_and_keeps_a_cut_short_recording(
    monkeypatch, tmp_path, quit_during_drain
):
    from pathlib import Path

    from conftest import FakeCapture, FakeSettingsStore, make_controller

    from stt_app.settings_store import AppSettings
    from stt_app.transcript_history import TranscriptHistoryStore

    transcriber = _transcriber()
    history = TranscriptHistoryStore(tmp_path / "history.json")
    settings = AppSettings(
        engine="elevenlabs",
        mode="streaming",
        has_elevenlabs_key=True,
        recordings_dir=str(tmp_path / "recordings"),
    )
    entered = threading.Event()
    release = threading.Event()
    draining = threading.Event()

    def block_audio(_socket):
        entered.set()
        assert release.wait(3)

    _FakeSocket.on_chunk = staticmethod(block_audio)
    _FakeSocket.on_commit = lambda ws: ws.say(
        message_type="committed_transcript", text="clean stop"
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: transcriber
    )
    controller, _app = make_controller(
        settings_store=FakeSettingsStore(settings), history_store=history
    )
    wav = b"RIFF captured synthetic audio"

    try:
        controller.start_recording()
        controller._stream_connect_thread.join(timeout=3)
        capture = controller._audio_capture
        capture._wav_bytes = wav
        socket = _FakeSocket.instances[-1]
        socket.say(message_type="committed_transcript", text="first text")
        session = transcriber._stream_session
        original_drain = session._drain_sender

        def record_drain(sender):
            draining.set()
            return original_drain(sender)

        monkeypatch.setattr(session, "_drain_sender", record_drain)
        capture.chunk_callback(b"first frame")
        assert entered.wait(3)
        capture.chunk_callback(b"second frame")
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert draining.wait(3)

        if quit_during_drain:
            controller.begin_transcription_shutdown()
        release.set()
        job.future.result(timeout=3)
        assert history.load() == []

        controller.shutdown()
        [entry] = history.load()
        assert entry.text == (
            "first text" if quit_during_drain else "first text clean stop"
        )
        if quit_during_drain:
            assert Path(entry.source_audio_path).read_bytes() == wav
        else:
            assert entry.source_audio_path == ""
        assert controller._text_inserter.calls == []
    finally:
        release.set()
        controller.shutdown()


@pytest.mark.parametrize(
    "outcome",
    [
        "empty",
        "partial",
        "send-error",
        "before-close-send-error",
        "own-close-send-error",
    ],
)
def test_cancel_while_stop_drains_separates_a_user_stop_from_a_failure(
    monkeypatch, tmp_path, outcome
):
    from pathlib import Path

    from conftest import FakeCapture, FakeSettingsStore, make_controller

    from stt_app.settings_store import AppSettings
    from stt_app.transcript_history import TranscriptHistoryStore

    transcriber = _transcriber()
    history = TranscriptHistoryStore(tmp_path / "history.json")
    settings = AppSettings(
        engine="elevenlabs",
        mode="streaming",
        has_elevenlabs_key=True,
        recordings_dir=str(tmp_path / "recordings"),
    )
    entered = threading.Event()
    release = threading.Event()
    draining = threading.Event()
    allow_drain = threading.Event()
    late_send_error = outcome in {"before-close-send-error", "own-close-send-error"}

    def send_audio(_socket):
        entered.set()
        assert release.wait(3)
        if outcome == "send-error" or late_send_error:
            raise OSError("connection disconnected during send")

    _FakeSocket.on_chunk = staticmethod(send_audio)
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: transcriber
    )
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings), history_store=history
    )
    failures = []
    controller.background_transcription_failed.connect(failures.append)
    wav = b"RIFF captured synthetic audio"
    previous_retry = b"RIFF separate failed recording"

    try:
        controller.start_recording()
        controller._stream_connect_thread.join(timeout=3)
        capture = controller._audio_capture
        capture._wav_bytes = wav
        socket = _FakeSocket.instances[-1]
        if outcome == "partial":
            socket.say(message_type="committed_transcript", text="first text")
        session = transcriber._stream_session
        original_drain = session._drain_sender

        def record_drain(sender):
            draining.set()
            if late_send_error:
                assert allow_drain.wait(3)
            return original_drain(sender)

        monkeypatch.setattr(session, "_drain_sender", record_drain)
        if late_send_error:
            monkeypatch.setattr(elevenlabs_realtime, "_DRAIN_TIMEOUT_S", 0.05)
            if outcome == "before-close-send-error":
                close_owner, close_name = session, "_close_socket"
            else:
                close_owner, close_name = socket, "close"
            close = getattr(close_owner, close_name)

            def close_after_failing_write():
                assert session._closing.is_set() == (outcome == "own-close-send-error")
                release.set()
                session._sender.join(timeout=2)
                assert not session._sender.is_alive()
                close()

            monkeypatch.setattr(close_owner, close_name, close_after_failing_write)
        controller._hold_failed_audio_for_retry(previous_retry, "")
        capture.chunk_callback(b"first frame")
        assert entered.wait(3)
        capture.chunk_callback(b"second frame")
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        assert draining.wait(3)
        controller.cancel_current_action()
        allow_drain.set()
        if not late_send_error:
            release.set()
        job.future.result(timeout=3)
        app.processEvents()

        assert job.token not in controller._jobs
        assert socket.closed
        assert [base64.b64decode(item["audio_base_64"]) for item in socket.sent] == [
            b"first frame"
        ]
        assert controller._text_inserter.calls == []
        if outcome in {"send-error", "before-close-send-error"}:
            assert len(failures) == 1
            assert "connection disconnected during send" in failures[0]
            assert controller._last_failed_wav_bytes == wav
        else:
            assert failures == []
            assert controller._last_failed_wav_bytes == previous_retry
        if outcome == "partial":
            [entry] = history.load()
            assert entry.text == "first text"
            assert Path(entry.source_audio_path).read_bytes() == wav
        else:
            assert history.load() == []
    finally:
        allow_drain.set()
        release.set()
        controller.shutdown()
