"""Quitting with work pending: what the quit window is told, what a wait
does, and which recordings a quit keeps for the next start."""

from __future__ import annotations

import concurrent.futures
import http.client
import io
import json
import logging
import os
import threading
import time
import wave
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import (
    FakeCapture,
    FakeOverlay,
    FakeSettingsStore,
    FakeStreamingTranscriber,
    FakeTextInserter,
    FakeWindowFocusHelper,
    create_directory_alias,
    make_controller,
)

from stt_app.audio_capture import AudioCapture, WarmMicrophoneStream
from stt_app.config import FALLBACK_HOTKEY
from stt_app.controller import PendingQuitWork
from stt_app.history_audio import resolve_history_audio_path
from stt_app.main import (
    _adopt_recoverable_last_recording,
    _offer_unfinished_recordings,
    _without_transcribed_recordings,
)
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_store import AppSettings
from stt_app.transcriber._pcm_audio import pcm16_wav_bytes
from stt_app.transcriber.base import (
    request_transcription_shutdown,
    reset_transcription_shutdown_for_tests,
)
from stt_app.transcriber.openai_provider import OpenAITranscriber
from stt_app.transcript_history import TranscriptHistoryEntry, TranscriptHistoryStore
from stt_app.unfinished_recordings import UnfinishedRecordingStore

COHERE_MODEL_SIZE = "cohere-transcribe-03-2026"


class _DeferredExecutor:
    """Takes work without running it: every job stays in the queue."""

    def __init__(self):
        self.calls = []

    def submit(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))

    def shutdown(self, wait=False, cancel_futures=False):
        pass


class _DoneExecutor:
    """Runs work at once and hands back a finished future."""

    def submit(self, fn, *args, **kwargs):
        future = concurrent.futures.Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:
            future.set_exception(exc)
        return future

    def shutdown(self, wait=False, cancel_futures=False):
        pass


def _controller(monkeypatch, tmp_path, **settings_overrides):
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _s, **kw: FakeStreamingTranscriber(),
    )
    FakeCapture.instances = []
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
        model_size="small",
        silence_gate_enabled=False,
        **settings_overrides,
    )
    overlay = FakeOverlay()
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    history = TranscriptHistoryStore(tmp_path / "history.json")
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        text_inserter=FakeTextInserter(),
        window_focus_helper=FakeWindowFocusHelper(),
        history_store=history,
        unfinished_recording_store=unfinished,
        logger=logging.getLogger("test.controller.quit"),
    )
    controller._executor = _DeferredExecutor()
    return controller, app, overlay, unfinished, history


def _record(controller, audio: bytes) -> int:
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = audio
    controller.stop_recording()
    return controller._active_request_token


def test_nothing_pending_quits_without_asking(monkeypatch, tmp_path):
    controller, app, _overlay, _unfinished, _history = _controller(
        monkeypatch, tmp_path
    )

    assert controller.quit_pending_work() == PendingQuitWork()
    assert controller.quit_pending_work().asks_before_quit is False
    controller.shutdown()
    _ = app


def test_queued_and_open_recordings_are_reported_as_pending(monkeypatch, tmp_path):
    controller, app, _overlay, _unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    _record(controller, b"RIFF-one")
    _record(controller, b"RIFF-two")
    controller.start_recording()

    pending = controller.quit_pending_work()

    assert pending.recording is True
    assert pending.transcribing == 2
    assert pending.can_wait and pending.asks_before_quit
    controller.shutdown()
    _ = app


def test_quit_waits_for_a_file_transcription_through_history_commit(
    monkeypatch, tmp_path
):
    controller, app, _overlay, _unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    source = tmp_path / "import.wav"
    source.write_bytes(b"RIFF original audio")
    save_started = threading.Event()
    release_save = threading.Event()
    append = controller._append_transcript_history

    def append_later(*args, **kwargs):
        save_started.set()
        if not release_save.wait(5):
            raise TimeoutError("test never released the history write")
        return append(*args, **kwargs)

    monkeypatch.setattr(controller, "_append_transcript_history", append_later)
    monkeypatch.setattr(
        controller, "_transcribe_import_worker", lambda *_: "transcript"
    )
    result = []
    worker = threading.Thread(
        target=lambda: result.append(controller.transcribe_audio_file(str(source))),
        daemon=True,
    )
    worker.start()
    try:
        assert save_started.wait(5)
        pending = controller.quit_pending_work()
        assert pending.transcribing == 1
        assert pending.can_wait and pending.asks_before_quit
    finally:
        release_save.set()
        worker.join(timeout=5)
        controller.shutdown()

    assert not worker.is_alive()
    assert result == [(True, "transcript")]
    assert controller.quit_pending_work().transcribing == 0
    assert history.load()[0].text == "transcript"
    assert source.read_bytes() == b"RIFF original audio"
    _ = app


@pytest.mark.parametrize("entry_point", ["dictation", "import"])
def test_quit_during_connection_sends_no_audio(monkeypatch, tmp_path, entry_point):
    controller, app, _overlay, _unfinished, history = _controller(
        monkeypatch, tmp_path, engine="openai"
    )
    transcriber = OpenAITranscriber(api_key="synthetic-key")
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: transcriber
    )
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    sent = []

    class Connection:
        def sendall(self, data):
            sent.append(data)

        def makefile(self, *_args, **_kwargs):
            reply = b'{"text":"finished"}'
            return io.BytesIO(
                b"HTTP/1.1 200 OK\r\nContent-Length: "
                + str(len(reply)).encode()
                + b"\r\n\r\n"
                + reply
            )

        def close(self):
            pass

    def connect(connection):
        # Shutdown publishes this before it saves unfinished work and marks
        # running dictation jobs as aborting. Imports have no such job flag.
        request_transcription_shutdown()
        connection.sock = Connection()

    monkeypatch.setattr(http.client.HTTPSConnection, "connect", connect)
    audio = b"RIFF synthetic audio"
    try:
        if entry_point == "dictation":
            token = controller._next_request_token()
            job = controller._register_transcription_job(
                token, controller.settings, "batch", source_recording_id=""
            )
            controller._transcribe_worker(token, audio, controller.settings, job)
        else:
            controller._executor = _DoneExecutor()
            source = tmp_path / "import.wav"
            source.write_bytes(audio)
            controller.transcribe_audio_file(str(source))

        assert len(sent) == 1 and sent[0].endswith(b"\r\n\r\n")
        assert not history.load()
    finally:
        controller.shutdown()
    _ = app


def test_a_quit_keeps_every_queued_recording_and_the_open_one(monkeypatch, tmp_path):
    """The managed last recording holds the newest recording only, so before
    this a quit with a queue dropped all the older ones, and the open capture
    as well."""
    controller, app, _overlay, unfinished, _history = _controller(monkeypatch, tmp_path)
    first = _record(controller, b"RIFF-one")
    second = _record(controller, b"RIFF-two")
    first_id = controller._jobs[first].source_recording_id
    second_id = controller._jobs[second].source_recording_id
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = b"RIFF-open"

    controller.shutdown()

    kept = unfinished.list_recordings()
    assert sorted(item.path.read_bytes() for item in kept) == [
        b"RIFF-one",
        b"RIFF-open",
        b"RIFF-two",
    ]
    ids = {item.recording_id for item in kept}
    assert {first_id, second_id} <= ids
    _ = app


@pytest.mark.parametrize("keep_warm", [False, True])
def test_quit_keeps_known_text_and_audio_before_clipboard_restore_and_native_close(
    monkeypatch, tmp_path, keep_warm
):
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, engine="deepgram"
    )
    ready = _record(controller, b"RIFF-ready")
    pending = _record(controller, b"RIFF-pending")
    controller._publish_final_transcript(controller._jobs[ready], "finished batch")
    pending_id = controller._jobs[pending].source_recording_id

    close_started = threading.Event()
    release_close = threading.Event()
    observations = []
    block = np.full((1600, 1), 0.1, dtype=np.float32)
    transcriber = FakeStreamingTranscriber()

    class NativeInput:
        active = True
        closed = False

        def start(self):
            pass

        def stop(self):
            self.active = False

        def close(self):
            close_started.set()
            self.closed = release_close.wait(5)

    stream = NativeInput()

    def open_input(*, callback, **_kwargs):
        stream.callback = callback
        return stream, 0.0

    monkeypatch.setattr("stt_app.audio_capture._open_input_stream", open_input)
    monkeypatch.setattr("stt_app.controller.AudioCapture", AudioCapture)
    monkeypatch.setattr(
        "stt_app.audio_devices.resolve_input_device", lambda _name: None
    )
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_args, **_kwargs: transcriber
    )
    if keep_warm:
        controller._warm_mic_stream = WarmMicrophoneStream()
        assert controller._warm_mic_stream.ensure_started()
    controller._settings = replace(controller.settings, mode="streaming")
    controller.start_recording()
    capture = controller._audio_capture
    assert capture.uses_warm_stream is keep_warm
    controller._stream_connect_done.result(timeout=5)
    feeder = threading.Thread(
        target=stream.callback, args=(block, len(block), None, None)
    )
    feeder.start()
    feeder.join(5)
    assert not feeder.is_alive()
    assert len(transcriber.chunks) == 1

    def observe_recovery():
        recordings = unfinished.list_recordings()
        open_frames = []
        for item in recordings:
            audio = item.path.read_bytes()
            if audio[8:12] == b"WAVE":
                with wave.open(io.BytesIO(audio), "rb") as wav:
                    open_frames.append(wav.getnframes())
        return (
            sorted(entry.text for entry in history.load()),
            any(item.recording_id == pending_id for item in recordings),
            open_frames,
        )

    def restore_clipboard():
        observations.append(("clipboard restore", observe_recovery()))
        # The driver can still deliver blocks as clipboard restoration waits.
        # A committed quit has already ended this recording.
        stream.callback(block, len(block), None, None)

    monkeypatch.setattr(
        controller, "_flush_pending_clipboard_restore", restore_clipboard
    )

    def inspect_during_close():
        try:
            if close_started.wait(5):
                observations.append(("native close", observe_recovery()))
        finally:
            release_close.set()

    inspector = threading.Thread(target=inspect_during_close, daemon=True)
    inspector.start()
    try:
        controller.shutdown()
    finally:
        release_close.set()
        inspector.join(5)

    recovered = (["finished batch", "stream"], True, [len(block)])
    assert observations == [
        ("clipboard restore", recovered),
        ("native close", recovered),
    ]
    assert capture.callback_count == 1
    assert stream.closed
    assert transcriber.aborted
    assert controller._text_inserter.calls == []
    _ = app


@pytest.mark.parametrize("refuse_history", [False, True])
def test_quit_keeps_audio_for_an_incomplete_result_without_opening_the_archive(
    monkeypatch, tmp_path, refuse_history
):
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        language_mode="de",
        recordings_dir=str(tmp_path / "archived"),
    )
    first = _record(controller, b"RIFF-incomplete")
    recording_id = controller._jobs[first].source_recording_id
    controller._settings = replace(controller.settings, language_mode="en")
    pending = _record(controller, b"RIFF-pending")
    pending_id = controller._jobs[pending].source_recording_id
    text = "first [no text returned for 3:00-6:00] rest"
    controller._publish_final_transcript(controller._jobs[first], text)

    archive_attempts = []

    def refuse_move(recording, *_args, **_kwargs):
        archive_attempts.append(recording.recording_id)
        raise TimeoutError("recordings archive unavailable")

    def refuse_entry(*_args, **_kwargs):
        raise PermissionError("history write blocked")

    monkeypatch.setattr(unfinished, "move_to", refuse_move)
    if refuse_history:
        monkeypatch.setattr(history, "add_entry", refuse_entry)

    controller.shutdown()

    assert archive_attempts == []
    pending_recording = unfinished.find(pending_id)
    assert pending_recording.path.read_bytes() == b"RIFF-pending"
    kept = unfinished.find(recording_id)
    assert kept.path.read_bytes() == b"RIFF-incomplete"
    assert kept.language_mode == "de"
    entries = history.load()
    offered = _without_transcribed_recordings(
        unfinished.list_recordings(), history, unfinished
    )
    if refuse_history:
        assert entries == []
        assert kept in offered
    else:
        [entry] = entries
        assert entry.text == text
        assert entry.source_audio_path == os.path.abspath(kept.path)
        assert kept not in offered
    assert pending_recording in offered
    assert kept.path.is_file()
    _ = app


@pytest.mark.parametrize(
    ("cutoff", "cancel", "refuse_history"),
    [
        ("cleanup", "", False),
        ("queued", "", False),
        ("queued", "before", False),
        ("queued", "after", False),
        ("queued", "", True),
        ("queued", "before", True),
        ("delivered", "", False),
        ("transcribing", "", False),
    ],
)
def test_quit_keeps_a_finished_batch_once_at_the_qt_handoff(
    monkeypatch, tmp_path, cutoff, cancel, refuse_history
):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    started = threading.Event()
    finish = threading.Event()
    cleaning = threading.Event()
    finish_cleanup = threading.Event()

    class _BatchTranscriber(FakeStreamingTranscriber):
        def transcribe_batch(self, audio_source):
            assert audio_source == b"RIFF-first"
            started.set()
            assert finish.wait(5)
            return "finished batch"

        @property
        def runtime_device(self):
            cleaning.set()
            assert finish_cleanup.wait(5)
            return "cpu"

    def refuse(*args, **kwargs):
        raise PermissionError("history write blocked")

    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_kw: _BatchTranscriber()
    )
    if refuse_history:
        monkeypatch.setattr(history, "add_entry", refuse)

    first = _record(controller, b"RIFF-first")
    first_id = controller._jobs[first].source_recording_id
    # A later recording moves the first to the unfinished store. Successful
    # delivery at shutdown must retire that secured copy, using the first ID.
    second = _record(controller, b"RIFF-second")
    second_id = controller._jobs[second].source_recording_id
    assert first_id and second_id and first_id != second_id
    worker_fn, args, kwargs = controller._executor.calls[0]
    worker = threading.Thread(target=worker_fn, args=args, kwargs=kwargs)
    worker.start()
    try:
        assert started.wait(5)
        if cancel == "before":
            controller.cancel_queued_transcription(first)
        if cutoff != "transcribing":
            finish.set()
            assert cleaning.wait(5)
        if cancel == "after":
            controller.cancel_queued_transcription(first)
        if cutoff in {"queued", "delivered"}:
            finish_cleanup.set()
            worker.join(5)
            assert not worker.is_alive()
        if cutoff == "delivered":
            app.processEvents()
            assert [entry.text for entry in history.load()] == ["finished batch"]
        else:
            assert history.load() == []

        inserted = list(controller._text_inserter.calls)
        controller.shutdown()
        finish.set()
        finish_cleanup.set()
        worker.join(5)
        assert not worker.is_alive()
        app.processEvents()

        saved = cutoff != "transcribing" and not refuse_history
        entries = history.load()
        assert [(entry.source_recording_id, entry.text) for entry in entries] == (
            [(first_id, "finished batch")] if saved else []
        )
        kept = {
            item.recording_id: item.path.read_bytes()
            for item in unfinished.list_recordings()
        }
        assert kept == (
            {second_id: b"RIFF-second"}
            if saved
            else {first_id: b"RIFF-first", second_id: b"RIFF-second"}
        )
        assert controller._text_inserter.calls == inserted
    finally:
        finish.set()
        finish_cleanup.set()
        worker.join(5)
        controller.shutdown()


def test_quit_keeps_a_finished_batch_once_when_it_was_a_retry(monkeypatch, tmp_path):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    token = _record(controller, b"RIFF-retry")
    recording_id = controller._jobs[token].source_recording_id
    controller._on_transcription_failed("first attempt failed", request_token=token)
    assert controller.retry_last_transcription()
    worker_fn, args, kwargs = controller._executor.calls[-1]
    worker = threading.Thread(target=worker_fn, args=args, kwargs=kwargs)
    worker.start()
    try:
        worker.join(5)
        assert not worker.is_alive()
        assert history.load() == []

        controller.shutdown()
        app.processEvents()

        [entry] = history.load()
        assert (entry.text, entry.source_recording_id) == ("batch", recording_id)
        assert unfinished.list_recordings() == []
        assert controller._text_inserter.calls == []
    finally:
        controller.shutdown()


def test_a_quit_does_not_keep_a_finished_or_cancelled_recording(monkeypatch, tmp_path):
    """A finished transcript waiting for its paste is in history, and the user
    stopped a cancelled one: offering either at the next start would make a
    second transcript of the same dictation."""
    controller, app, _overlay, unfinished, _history = _controller(monkeypatch, tmp_path)
    finished = _record(controller, b"RIFF-finished")
    cancelled = _record(controller, b"RIFF-cancelled")
    running = _record(controller, b"RIFF-running")
    controller._jobs[finished].insertion_deferred = True
    controller._jobs[cancelled].aborting = True

    controller.shutdown()

    assert [item.path.read_bytes() for item in unfinished.list_recordings()] == [
        b"RIFF-running"
    ]
    _ = (running, app)


def test_a_quit_keeps_the_failures_waiting_for_retry_once_each(monkeypatch, tmp_path):
    controller, app, _overlay, unfinished, _history = _controller(monkeypatch, tmp_path)
    controller._recorded_at_by_recording_id["older"] = datetime.fromisoformat(
        "2026-10-09T09:01:02"
    )
    controller._hold_failed_audio_for_retry(b"RIFF-older", "older")
    controller._hold_failed_audio_for_retry(b"RIFF-newer", "newer")
    # A retry of the newest failure is running: the same recording twice.
    token = controller._next_request_token()
    controller._store_request_audio(token, b"RIFF-newer", controller._settings)
    controller._register_transcription_job(
        token, controller._settings, "batch", source_recording_id="newer"
    )

    controller.shutdown()

    kept = {item.recording_id: item for item in unfinished.list_recordings()}
    assert set(kept) == {"older", "newer"}
    assert kept["older"].recorded_at == datetime.fromisoformat("2026-10-09T09:01:02")
    assert kept["newer"].path.read_bytes() == b"RIFF-newer"
    _ = app


def test_a_quit_keeps_each_recordings_language_with_it(monkeypatch, tmp_path):
    """Owner decision 2026-10-17: Retry uses the language a recording was made
    in, also after a restart, so the file a quit writes names it -- the queued
    jobs by their own snapshot, a failure waiting for Retry by what was
    recorded for it, the open capture by the session's -- and "" (unknown)
    where this process never knew."""
    controller, app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path, language_mode="en"
    )
    _record(controller, b"RIFF-english")
    controller.set_language_mode("de")
    _record(controller, b"RIFF-german")
    controller._recorded_language_by_recording_id["failed"] = "fr"
    controller._hold_failed_audio_for_retry(b"RIFF-failed", "failed")
    controller._hold_failed_audio_for_retry(b"RIFF-unknown", "")
    controller.set_language_mode("auto")
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = b"RIFF-open"
    controller.set_language_mode("es")

    controller.shutdown()

    kept = {
        item.path.read_bytes(): item.language_mode
        for item in unfinished.list_recordings()
    }
    assert kept == {
        b"RIFF-english": "en",
        b"RIFF-german": "de",
        b"RIFF-failed": "fr",
        b"RIFF-unknown": "",
        b"RIFF-open": "auto",
    }
    _ = app


def test_a_quit_during_a_fallback_retry_keeps_the_recorded_language(
    monkeypatch, tmp_path
):
    """A retry whose engine does not offer the recorded language runs in the
    selected one (`_retry_settings`). The file a quit writes for it still names
    the language the recording was made in: the job's own is the fallback's,
    and the next start would pin that for good."""
    controller, app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path, language_mode="auto"
    )
    token = _record(controller, b"RIFF-auto")
    controller._on_transcription_failed("boom", request_token=token)
    controller._settings = replace(
        controller._settings, model_size=COHERE_MODEL_SIZE, language_mode="de"
    )
    assert controller.retry_last_transcription() is True
    retry = controller._jobs[controller._active_request_token]
    assert retry.settings.language_mode == "de", "the fallback did not run"

    controller.shutdown()

    [kept] = unfinished.list_recordings()
    assert kept.language_mode == "auto"
    _ = app


def test_waiting_to_quit_stops_the_open_recording(monkeypatch, tmp_path):
    controller, app, _overlay, _unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    controller.start_recording()

    controller.hold_for_quit()

    assert controller._audio_capture is None, "the open recording was not stopped"
    assert controller.quit_pending_work().transcribing == 1
    controller.shutdown()
    _ = app


def test_a_new_recording_during_the_wait_calls_the_quit_off(monkeypatch, tmp_path):
    """Owner decision 2026-10-09: the wait used to refuse a new recording
    until "Don't quit" was chosen. Dictating again now releases the hold,
    tells the quit window to close and records as usual."""
    controller, app, _overlay, _unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    tray_messages = []
    canceled = []
    controller.busy_overlay_error.connect(tray_messages.append)
    controller.quit_canceled_by_recording.connect(lambda: canceled.append(True))
    controller.hold_for_quit()
    starts = len(FakeCapture.instances)

    controller.start_recording()

    assert len(FakeCapture.instances) == starts + 1, "the recording was refused"
    assert controller._audio_capture is not None
    assert canceled == [True]
    # True even when the start is then refused further down: it names the
    # request (hotkey, Record button or tray), not a recording that may not
    # have started.
    assert any(
        message.startswith("Quit canceled by the request to record")
        for message in tray_messages
    ), tray_messages
    # The hold is gone: a stray hold-free poll path must not stop it, and a
    # second start emits nothing more.
    assert controller._quit_hold is False
    controller.stop_recording()
    controller.start_recording()
    assert canceled == [True]
    controller.shutdown()
    _ = app


def _kept_recording(unfinished, audio=b"RIFF-kept", recording_id="kept1"):
    unfinished.save(
        audio,
        recording_id=recording_id,
        recorded_at=datetime.fromisoformat("2026-01-01T00:00:00"),
    )
    return unfinished.find(recording_id)


def test_a_transcribed_unfinished_recording_goes_to_history_and_its_file_goes(
    monkeypatch, tmp_path
):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(
        controller, "_transcribe_import_worker", lambda *_a: "  hello again  "
    )
    recording = _kept_recording(unfinished)

    ok, text = controller.transcribe_unfinished_recording(recording)

    assert (ok, text) == (True, "hello again")
    [entry] = history.load()
    assert entry.text == "hello again"
    assert entry.source_recording_id == "kept1"
    assert unfinished.list_recordings() == []
    controller.shutdown()
    _ = app


def test_an_unfinished_recording_is_transcribed_in_the_language_it_was_made_in(
    monkeypatch, tmp_path
):
    """The startup notice is the Retry after a restart: the file's own language
    wins over the selection of the moment, and a file that names none (an
    earlier version's) is transcribed in the selection."""
    controller, app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path, language_mode="de"
    )
    controller._executor = _DoneExecutor()
    seen = []

    def _worker(_path, settings, _progress):
        seen.append(settings.language_mode)
        return "text"

    monkeypatch.setattr(controller, "_transcribe_import_worker", _worker)
    unfinished.save(
        b"RIFF-english",
        recording_id="known1",
        recorded_at=datetime.fromisoformat("2026-01-01T00:00:00"),
        language_mode="en",
    )
    known = unfinished.find("known1")
    unknown = _kept_recording(unfinished, recording_id="unknown1")

    assert controller.transcribe_unfinished_recording(known)[0] is True
    assert controller.transcribe_unfinished_recording(unknown)[0] is True

    assert seen == ["en", "de"]
    assert controller.settings.language_mode == "de"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("model_size", "recorded", "label"),
    [
        # Cohere never offers Auto and would be forced to German.
        pytest.param(COHERE_MODEL_SIZE, "auto", "Auto", id="cohere has no auto"),
    ],
)
def test_an_unfinished_recordings_language_is_kept_only_where_the_engine_offers_it(
    monkeypatch, tmp_path, caplog, model_size, recorded, label
):
    """The restart's Retry runs under the engine and model selected now. A
    recorded language they do not offer would reach the provider's own
    normalization, which substitutes one; the language selected now is one
    the user picked for this engine (`_retry_settings` decides the same way
    for the in-process Retry). The startup notice is told which language ran."""
    caplog.set_level(logging.INFO)
    controller, app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path, language_mode="en"
    )
    controller._settings = replace(controller._settings, model_size=model_size)
    controller._executor = _DoneExecutor()
    seen = []

    def _worker(_path, settings, _progress):
        seen.append(settings.language_mode)
        return "text"

    monkeypatch.setattr(controller, "_transcribe_import_worker", _worker)
    unfinished.save(
        b"RIFF-spoken",
        recording_id="spoken1",
        recorded_at=datetime.fromisoformat("2026-01-01T00:00:00"),
        language_mode=recorded,
    )
    recording = unfinished.find("spoken1")

    assert controller.transcribe_unfinished_recording(recording)[0] is True

    assert seen == ["en"]
    assert "retry_recorded_language_not_offered recording_id=spoken1" in caplog.text
    assert controller.unfinished_recording_language_note(recording) == (
        "English",
        label,
    )
    assert controller.settings.language_mode == "en"
    controller.shutdown()
    _ = app


def test_an_unfinished_recording_names_the_language_that_ran_not_a_stale_selection(
    monkeypatch, tmp_path
):
    """The saved selection is not offered by the engine either (Fun-ASR
    has no Afrikaans): the provider's own normalization runs Auto, so
    that is what is requested and what the startup notice names."""
    controller, app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path, language_mode="af"
    )
    controller._settings = replace(controller._settings, engine="funasr")
    controller._executor = _DoneExecutor()
    seen = []

    def _worker(_path, settings, _progress):
        seen.append(settings.language_mode)
        return "text"

    monkeypatch.setattr(controller, "_transcribe_import_worker", _worker)
    unfinished.save(
        b"RIFF-spoken",
        recording_id="spoken1",
        recorded_at=datetime.fromisoformat("2026-01-01T00:00:00"),
        language_mode="af",
    )
    recording = unfinished.find("spoken1")

    assert controller.transcribe_unfinished_recording(recording)[0] is True

    assert seen == ["auto"]
    assert controller.unfinished_recording_language_note(recording) == (
        "Auto",
        "Afrikaans",
    )
    controller.shutdown()
    _ = app


def test_an_unfinished_recording_in_an_offered_language_needs_no_note(
    monkeypatch, tmp_path
):
    controller, app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path, language_mode="en"
    )
    unfinished.save(
        b"RIFF-spoken",
        recording_id="spoken1",
        recorded_at=datetime.fromisoformat("2026-01-01T00:00:00"),
        language_mode="de",
    )

    note = controller.unfinished_recording_language_note
    assert note(unfinished.find("spoken1")) is None
    assert note(_kept_recording(unfinished, recording_id="unknown1")) is None
    controller.shutdown()
    _ = app


def test_a_fallback_language_keeps_the_recording_like_a_gap_does(monkeypatch, tmp_path):
    """The recorded language was not offered, so the transcript is in another
    language than the speech. The WAV was deleted after the success (recording
    retention off): nothing was left to retranscribe in the right language. It
    stays, History's entry points at it (Retranscribe there takes a language),
    and a recording that fell back nowhere is deleted as before."""
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, language_mode="de"
    )
    controller._settings = replace(controller._settings, model_size=COHERE_MODEL_SIZE)
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hallo")
    for recording_id, language in (("fell1", "auto"), ("plain1", "en")):
        unfinished.save(
            b"RIFF-spoken",
            recording_id=recording_id,
            recorded_at=datetime.fromisoformat("2026-01-01T00:00:00"),
            language_mode=language,
        )
    fell = unfinished.find("fell1")
    plain = unfinished.find("plain1")

    assert controller.transcribe_unfinished_recording(fell)[0] is True
    assert controller.transcribe_unfinished_recording(plain)[0] is True

    assert fell.path.is_file()
    assert not plain.path.exists()
    entries = {entry.source_recording_id: entry for entry in history.load()}
    assert entries["fell1"].source_audio_path == os.path.abspath(fell.path)
    assert entries["plain1"].source_audio_path == ""
    controller.shutdown()
    _ = app


def test_recovery_fallback_keeps_its_audio_out_of_the_pruned_archive(
    monkeypatch, tmp_path
):
    archive = tmp_path / "recordings"
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        language_mode="de",
        save_all_recordings=True,
        recordings_dir=str(archive),
        recordings_max_count=1,
    )
    controller._settings = replace(controller._settings, model_size=COHERE_MODEL_SIZE)
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hallo")
    unfinished.save(
        b"RIFF-spoken",
        recording_id="fell1",
        recorded_at=datetime.fromisoformat("2026-01-01T00:00:00"),
        language_mode="auto",
    )
    recording = unfinished.find("fell1")

    assert controller.transcribe_unfinished_recording(recording)[0] is True

    assert not recording.path.exists()
    kept = Path(history.load()[0].source_audio_path)
    assert kept.read_bytes() == b"RIFF-spoken"
    assert kept == archive / recording.path.name.replace("unfinished_", "kept_", 1)
    (archive / "recording_20260102_000000_000000.wav").write_bytes(b"RIFF-newer")
    controller._prune_recordings(str(archive), 1)
    assert kept.read_bytes() == b"RIFF-spoken"
    controller.shutdown()
    _ = app


def test_a_transcript_with_a_gap_keeps_its_recording(monkeypatch, tmp_path):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(
        controller,
        "_transcribe_import_worker",
        lambda *_a: "first [no text returned for 3:00-6:00] rest",
    )
    recording = _kept_recording(unfinished)

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    assert recording.path.is_file()
    assert history.load()[0].source_audio_path == os.path.abspath(recording.path)
    controller.shutdown()
    _ = app


def test_a_transcribed_unfinished_recording_waits_for_the_re_paste(
    monkeypatch, tmp_path
):
    """Owner's idea 2026-10-09: nothing is pasted on its own -- the window it
    was dictated for is long gone -- but the transcript is listed as not
    inserted, so the re-paste hotkey pastes it at the current caret, and it
    counts as not inserted."""
    controller, app, overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(
        controller, "_transcribe_import_worker", lambda *_a: "hello again"
    )
    recording = _kept_recording(unfinished)

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    assert controller._text_inserter.calls == [], "pasted without being asked"
    [row] = controller._undelivered_inserts
    assert row.text == "hello again"
    assert row.parts[0][0] == history.load()[0], "an edit must reach the row"
    assert overlay.queue_kinds[-1] == ["undelivered"]
    # No insert was ever attempted for it, so it is not "Not inserted"
    # (owner's decision 2026-10-17); the status stays the row's first words,
    # before the part the one-line row elides, and the time the recording was
    # made follows it, as every row shows it.
    label = overlay.queue_updates[-1][0][1]
    assert label.startswith("From earlier session · 00:00:00 · "), label
    assert "Not inserted" not in label
    # Still counted and still pasted by the re-paste.
    assert overlay.badge.startswith("1 not inserted")
    assert controller.quit_pending_work().not_inserted == 1

    controller.repaste_last_transcript()

    assert [call[0] for call in controller._text_inserter.calls] == ["hello again"]
    assert controller._undelivered_inserts == []
    assert overlay.queue_updates[-1] == []
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({}, "Not inserted"),
        ({"from_earlier_session": True}, "From earlier session"),
        ({"outside_text_field": True}, "Not in a text field"),
        ({"may_have_pasted": True}, "Possibly inserted, check the window"),
        # A failed re-paste whose keystroke went out marks the row in place;
        # that is what the user must know, wherever the row came from.
        (
            {"from_earlier_session": True, "may_have_pasted": True},
            "Possibly inserted, check the window",
        ),
    ],
)
def test_a_waiting_rows_status_is_its_first_words(changes, status):
    from stt_app.controller import DictationController, _UndeliveredInsert

    row = _UndeliveredInsert(
        row_id=-1,
        text="hello again",
        created_at=datetime.fromisoformat("2026-10-09T09:01:02"),
        **{"may_have_pasted": False, **changes},
    )

    assert (
        DictationController._undelivered_row_label(row)
        == f'{status} · 09:01:02 · "hello again"'
    )


def test_unfinished_transcripts_are_listed_on_the_qt_thread(monkeypatch, tmp_path):
    """The startup notice transcribes on a worker thread; the row it leaves
    is listed by the controller's own thread, never from the worker."""
    import threading

    controller, app, _overlay, unfinished, _history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "later")
    recording = _kept_recording(unfinished)
    listed_on = []
    original = controller._record_undelivered_insert

    def _spy(*args, **kwargs):
        listed_on.append(threading.current_thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(controller, "_record_undelivered_insert", _spy)
    worker = threading.Thread(
        target=controller.transcribe_unfinished_recording, args=(recording,)
    )
    worker.start()
    worker.join(10)
    assert listed_on == [], "listed from the worker thread"
    deadline = time.monotonic() + 5
    while not listed_on and time.monotonic() < deadline:
        app.processEvents()
    assert listed_on == [threading.main_thread()]
    assert [row.text for row in controller._undelivered_inserts] == ["later"]
    controller.shutdown()
    _ = app


def test_a_transcribed_unfinished_recording_is_archived_like_any_recording(
    monkeypatch, tmp_path
):
    """With "Archive every recording" on, a dictation's audio stays in the
    recordings folder; a recording from the startup notice was deleted
    instead (owner's report 2026-10-09). It now joins the archive under the
    archive's own name, the retention count applies, and its history entry
    points at it."""
    import re

    archive = tmp_path / "recordings"
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        save_all_recordings=True,
        recordings_dir=str(archive),
        recordings_max_count=2,
    )
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hello")
    archive.mkdir()
    oldest = archive / "recording_20260101_000000_000000.wav"
    older = archive / "recording_20260102_000000_000000.wav"
    for age, path in ((200, oldest), (100, older)):
        path.write_bytes(b"RIFF-old")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
    recording = _kept_recording(unfinished)
    # Written by the quit, before every archived file: oldest of the three.
    kept_at = time.time() - 300
    os.utime(recording.path, (kept_at, kept_at))

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    assert unfinished.list_recordings() == []
    [entry] = history.load()
    archived = entry.source_audio_path
    assert os.path.dirname(archived) == os.path.abspath(archive)
    assert re.fullmatch(
        r"recording_20260101_000000_[0-9]{6}\.wav", os.path.basename(archived)
    ), archived
    with open(archived, "rb") as handle:
        assert handle.read() == b"RIFF-kept"
    # The count applies as to any archived recording, and this one counts as
    # the newest: pruned at once, its entry would point at nothing.
    assert not oldest.exists()
    assert older.exists()
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("interrupt", [False, True], ids=["refused", "interrupted"])
def test_recovery_keeps_original_and_archive_until_history_commits(
    monkeypatch, tmp_path, interrupt
):
    archive = tmp_path / "recordings"
    controller, app, _overlay, unfinished, _history = _controller(
        monkeypatch,
        tmp_path,
        save_all_recordings=True,
        recordings_dir=str(archive),
        recordings_max_count=1,
    )
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hello")
    archive.mkdir()
    existing = archive / "recording_20260101_010000_000000.wav"
    existing.write_bytes(b"RIFF-existing")
    then = time.time() - 300
    os.utime(existing, (then, then))
    recording = _kept_recording(unfinished)

    def _no_commit(*_args, **_kwargs):
        if interrupt:
            raise KeyboardInterrupt

    monkeypatch.setattr(controller, "_append_transcript_history", _no_commit)
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            controller.transcribe_unfinished_recording(recording)
    else:
        ok, message = controller.transcribe_unfinished_recording(recording)
        assert not ok and "hello" in message
        assert list(archive.iterdir()) == [existing]

    assert recording.path.read_bytes() == b"RIFF-kept"
    assert existing.read_bytes() == b"RIFF-existing"
    controller.shutdown()
    _ = app


def test_recovery_keeps_audio_linked_while_a_transcription_was_running(
    monkeypatch, tmp_path
):
    archive = tmp_path / "recordings"
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, save_all_recordings=True, recordings_dir=str(archive)
    )
    controller._executor = _DoneExecutor()
    recording = _kept_recording(unfinished)

    def transcribe(*_args):
        history.add_entry(
            TranscriptHistoryEntry.new(
                text="The earlier transcript with its audio",
                engine="local",
                model="small",
                mode="batch",
                source_audio_path=str(recording.path),
            ),
            max_items=20,
        )
        return "Result of the recovery transcription"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)

    ok, message = controller.transcribe_unfinished_recording(recording)

    assert not ok and "Result of the recovery transcription" in message
    assert recording.path.read_bytes() == b"RIFF-kept"
    assert [entry.text for entry in history.load()] == [
        "The earlier transcript with its audio"
    ]
    assert not archive.exists() or not any(archive.iterdir())
    controller.shutdown()
    _ = app


def test_recovery_retires_a_stale_row_without_calling_the_provider(
    monkeypatch, tmp_path
):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    recording = _kept_recording(unfinished)
    calls = []

    def _transcribe(*args):
        calls.append(args)
        return "Another result"

    monkeypatch.setattr(controller, "_transcribe_import_worker", _transcribe)
    dialog = _offer_unfinished_recordings(
        last_recording_store=controller._last_recording_store,
        history_store=history,
        unfinished_store=unfinished,
        transcribe=controller.transcribe_unfinished_recording,
        keep_dir=tmp_path / "recordings",
    )
    assert dialog is not None
    try:
        assert controller.transcribe_audio_file(str(recording.path))[0] is True
        dialog.transcribe_all_button.click()
        deadline = time.monotonic() + 5
        while dialog._running and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

        assert not dialog._running
        assert len(calls) == 1
        assert "linked" in dialog.table.item(0, 3).text().lower()
        assert not dialog.transcribe_all_button.isEnabled()
        assert dialog.reveal_button.isEnabled()
    finally:
        dialog.close()
        controller.shutdown()


@pytest.mark.parametrize(
    ("operation", "source"),
    [
        ("delete", "original"),
        ("move", "original"),
        ("transcribe", "original"),
        ("move", "alias"),
        ("delete", "managed"),
        ("transcribe", "completed managed"),
        ("delete", "archive and completed managed"),
        ("move", "archive and completed managed"),
        ("transcribe", "archive and completed managed"),
    ],
)
def test_recovery_leaves_the_audio_of_an_active_import(
    monkeypatch, tmp_path, operation, source
):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    last = controller._last_recording_store
    if source == "archive and completed managed":
        archive = tmp_path / "recordings"
        controller._settings = replace(
            controller.settings,
            save_last_wav=True,
            save_all_recordings=True,
            recordings_dir=str(archive),
        )
        _archive_capture(monkeypatch, controller, b"RIFF-kept", "live_provider_failure")
        [import_path] = archive.glob("*.wav")
    elif source in {"managed", "completed managed"}:
        state = last.save_recording(
            b"RIFF-kept", keep_after_success=source == "completed managed"
        )
        recording = _kept_recording(unfinished, recording_id=state.recording_id)
        import_path = last.audio_path
        blocked_archive = tmp_path / "blocked"
        blocked_archive.write_bytes(b"not a directory")
        controller._settings = replace(
            controller._settings, recordings_dir=str(blocked_archive)
        )
        monkeypatch.setattr(controller, "_holds_no_signal", lambda _bytes: False)
    else:
        recording = _kept_recording(unfinished)
        import_path = recording.path
        if source == "alias":
            alias = tmp_path / "aliased"
            create_directory_alias(alias, unfinished.directory)
            import_path = alias / recording.path.name
    import_read = threading.Event()
    release_import = threading.Event()
    provider_calls = []
    imported = []
    transcript = "Imported transcript"
    if source in {"managed", "completed managed", "archive and completed managed"}:
        transcript += " [no text returned for 0:00-0:10]"

    def _transcribe(path, *_args):
        provider_calls.append(
            path if isinstance(path, bytes) else Path(path).read_bytes()
        )
        if len(provider_calls) == 1:
            import_read.set()
            if not release_import.wait(10):
                raise TimeoutError("The test did not release the import")
        return transcript

    monkeypatch.setattr(controller, "_transcribe_import_worker", _transcribe)

    def _refuse_completion(**_kwargs):
        raise PermissionError("The last recording metadata is temporarily locked")

    with monkeypatch.context() as startup:
        if source == "managed":
            startup.setattr(last, "mark_completed", _refuse_completion)
        dialog = _offer_unfinished_recordings(
            last_recording_store=last,
            history_store=history,
            unfinished_store=unfinished,
            transcribe=controller.transcribe_unfinished_recording,
            keep_dir=tmp_path / "recordings",
        )
    assert dialog is not None
    if source == "archive and completed managed":
        assert last.load().status == "completed"
        [recording] = unfinished.list_recordings()
        assert (
            last.audio_path.read_bytes() == recording.path.read_bytes() == b"RIFF-kept"
        )
    worker = threading.Thread(
        target=lambda: imported.append(
            controller.transcribe_audio_file(str(import_path))
        ),
        daemon=True,
    )
    worker.start()
    try:
        assert import_read.wait(5)
        if operation == "transcribe":
            ok, message = controller.transcribe_unfinished_recording(recording)
            assert not ok and "in use" in message
        else:
            dialog.table.selectRow(0)
            monkeypatch.setattr(dialog, "_confirm_delete", lambda *_args: True)
            button = (
                dialog.delete_button if operation == "delete" else dialog.keep_button
            )
            button.click()
            assert "in use" in dialog.status_label.text()
            assert dialog.transcribe_all_button.isEnabled()
        assert recording.path.read_bytes() == b"RIFF-kept"
    finally:
        release_import.set()
        worker.join(5)
        dialog.close()
        controller.shutdown()
    assert imported == [(True, transcript)]
    assert provider_calls == [b"RIFF-kept"]
    [entry] = history.load()
    assert Path(entry.source_audio_path).read_bytes() == b"RIFF-kept"
    if source == "archive and completed managed":
        assert Path(entry.source_audio_path) == recording.path
    _ = app


@pytest.mark.parametrize("managed_slot", [False, True])
def test_import_leaves_the_audio_of_an_active_recovery(
    monkeypatch, tmp_path, managed_slot
):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    last = controller._last_recording_store
    if managed_slot:
        state = last.save_recording(b"RIFF-kept", keep_after_success=True)
        last.mark_completed(expected_recording_id=state.recording_id)
        recording = _kept_recording(unfinished, recording_id=state.recording_id)
        import_path = last.audio_path
    else:
        recording = _kept_recording(unfinished)
        import_path = recording.path
    recovery_read = threading.Event()
    release_recovery = threading.Event()
    provider_calls = []
    recovered = []

    def _transcribe(path, *_args):
        provider_calls.append(Path(path).read_bytes())
        if len(provider_calls) == 1:
            recovery_read.set()
            if not release_recovery.wait(10):
                raise TimeoutError("The test did not release recovery")
        return "Recovered transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", _transcribe)
    worker = threading.Thread(
        target=lambda: recovered.append(
            controller.transcribe_unfinished_recording(recording)
        ),
        daemon=True,
    )
    worker.start()
    try:
        assert recovery_read.wait(5)
        ok, message = controller.transcribe_audio_file(str(import_path))
        assert not ok and "in use" in message
    finally:
        release_recovery.set()
        worker.join(5)
        controller.shutdown()
    assert recovered == [(True, "Recovered transcript")]
    assert provider_calls == [b"RIFF-kept"]
    assert [entry.text for entry in history.load()] == ["Recovered transcript"]
    _ = app


def test_keep_last_recording_keeps_a_transcribed_unfinished_recording(
    monkeypatch, tmp_path
):
    """With "Keep last recording after successful transcription" on, a
    dictation's audio stays after its transcript; the notice's transcription
    deleted it. It goes to the recordings folder as a kept copy
    (`kept_<stamp>_<id>.wav`, counted by "Keep Recordings" since 2026-11-24:
    its transcript exists), and its entry points at it."""
    keep_dir = tmp_path / "recordings"
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, save_last_wav=True, recordings_dir=str(keep_dir)
    )
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hello")
    recording = _kept_recording(unfinished)

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    assert unfinished.list_recordings() == []
    kept = keep_dir / recording.path.name.replace("unfinished_", "kept_", 1)
    assert kept.read_bytes() == b"RIFF-kept"
    assert history.load()[0].source_audio_path == os.path.abspath(kept)
    controller.shutdown()
    _ = app


def test_a_failed_archive_prune_still_saves_the_transcript(monkeypatch, tmp_path):
    """A refused prune never loses the transcript or its archived audio."""
    archive = tmp_path / "recordings"
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, save_all_recordings=True, recordings_dir=str(archive)
    )
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hello")

    def _vanished(*_args, **_kwargs):
        raise FileNotFoundError("gone")

    monkeypatch.setattr(controller, "_prune_recordings", _vanished)
    recording = _kept_recording(unfinished)

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    [entry] = history.load()
    assert os.path.isfile(entry.source_audio_path), entry.source_audio_path
    assert os.path.dirname(entry.source_audio_path) == os.path.abspath(archive)
    controller.shutdown()
    _ = app


def test_an_unresolvable_recordings_folder_keeps_the_file_and_links_it(
    monkeypatch, tmp_path
):
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, save_all_recordings=True
    )
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hello")

    def _refuse():
        raise OSError("no recordings folder")

    monkeypatch.setattr(controller, "_resolve_recordings_dir", _refuse)
    recording = _kept_recording(unfinished)

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    assert recording.path.is_file()
    assert history.load()[0].source_audio_path == os.path.abspath(recording.path)
    controller.shutdown()
    _ = app


def test_the_prune_skips_an_archive_file_that_vanishes_meanwhile(monkeypatch, tmp_path):
    """Another prune or the user can delete an archive file between the
    listing and the age sort; the prune then goes on with the rest."""
    controller, app, _overlay, _unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    archive = tmp_path / "recordings"
    archive.mkdir()
    names = [f"recording_2026010{day}_000000_000000.wav" for day in (1, 2, 3)]
    for age, name in zip((300, 200, 100), names, strict=True):
        path = archive / name
        path.write_bytes(b"RIFF")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
    real_getmtime = os.path.getmtime

    def _getmtime(path):
        if os.path.basename(path) == names[1]:
            raise FileNotFoundError(path)
        return real_getmtime(path)

    monkeypatch.setattr("stt_app.controller.os.path.getmtime", _getmtime)

    controller._prune_recordings(str(archive), 1)

    assert not (archive / names[0]).exists()
    assert (archive / names[2]).exists()
    controller.shutdown()
    _ = app


def test_an_archive_copy_that_fails_keeps_the_file_and_links_it(monkeypatch, tmp_path):
    archive = tmp_path / "recordings"
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, save_all_recordings=True, recordings_dir=str(archive)
    )
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_a: "hello")

    def _refuse(*_args, **_kwargs):
        raise OSError("locked")

    monkeypatch.setattr("stt_app.controller.atomic_write_bytes", _refuse)
    recording = _kept_recording(unfinished)

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    assert recording.path.is_file(), "a failed copy deleted the recording"
    assert history.load()[0].source_audio_path == os.path.abspath(recording.path)
    controller.shutdown()
    _ = app


def test_a_gap_transcript_keeps_its_audio_out_of_the_pruned_archive(
    monkeypatch, tmp_path
):
    """The only audio of a transcript with a gap marker is never put where
    the archive's retention count could delete it."""
    archive = tmp_path / "recordings"
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        save_all_recordings=True,
        recordings_dir=str(archive),
        recordings_max_count=1,
    )
    controller._executor = _DoneExecutor()
    monkeypatch.setattr(
        controller,
        "_transcribe_import_worker",
        lambda *_a: "first [no text returned for 3:00-6:00] rest",
    )
    recording = _kept_recording(unfinished)

    ok, _text = controller.transcribe_unfinished_recording(recording)

    assert ok is True
    assert recording.path.is_file()
    assert history.load()[0].source_audio_path == os.path.abspath(recording.path)
    assert not archive.exists() or not any(archive.iterdir())
    controller.shutdown()
    _ = app


def test_a_failed_transcription_keeps_the_recording(monkeypatch, tmp_path):
    controller, app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()

    def _fail(*_args):
        raise RuntimeError("provider down")

    monkeypatch.setattr(controller, "_transcribe_import_worker", _fail)
    recording = _kept_recording(unfinished)

    ok, message = controller.transcribe_unfinished_recording(recording)

    assert (ok, message) == (False, "provider down")
    assert recording.path.is_file()
    assert history.load() == []
    controller.shutdown()
    _ = app


def test_the_wait_lasts_until_the_last_paste_has_settled(monkeypatch, tmp_path):
    """Quitting inside the restore window flushes the clipboard restore at
    once, and a target that reads the clipboard late then pastes the user's
    old clipboard instead of the transcript (review of 3ee1e23). A settling
    paste alone is no reason to ask, though."""
    controller, app, _overlay, _unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    remaining = [1.2]
    controller._text_inserter.paste_pace_remaining_s = lambda: remaining[0]

    pending = controller.quit_pending_work()

    assert pending.can_wait is True
    assert pending.asks_before_quit is False
    remaining[0] = 0.0
    assert controller.quit_pending_work().can_wait is False
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("legacy_metadata", [False, True])
def test_managed_import_retires_an_open_recovery_row_by_recording_id(
    monkeypatch, tmp_path, legacy_metadata
):
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, save_last_wav=True, save_all_recordings=False
    )
    last = controller._last_recording_store
    if legacy_metadata:
        last.audio_path.parent.mkdir(parents=True, exist_ok=True)
        last.audio_path.write_bytes(b"RIFF-kept")
        recording_id = "2026-11-24T10:00:00+00:00"
        last.state_path.write_text(
            json.dumps(
                {
                    "audio_path": str(last.audio_path),
                    "created_at": recording_id,
                    "status": "captured",
                    "keep_after_success": True,
                }
            ),
            encoding="utf-8",
        )
    else:
        recording_id = last.save_recording(
            b"RIFF-kept", keep_after_success=True
        ).recording_id
    controller._executor = _DoneExecutor()
    sources = []

    def transcribe(audio_source, *_args):
        sources.append(audio_source)
        return "Imported transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    dialog = _offer_unfinished_recordings(
        last_recording_store=last,
        history_store=history,
        unfinished_store=unfinished,
        transcribe=controller.transcribe_unfinished_recording,
        keep_dir=tmp_path / "recordings",
    )
    assert dialog is not None
    try:
        assert last.load().status == "completed"
        assert controller.transcribe_audio_file(
            str(last.audio_path), expected_recording_id=recording_id
        ) == (True, "Imported transcript")
        dialog.transcribe_all_button.click()
        deadline = time.monotonic() + 5
        while dialog._running and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert not dialog._running
        assert sources == [b"RIFF-kept"]
        [entry] = history.load()
        assert entry.source_recording_id == recording_id
        assert not dialog.transcribe_all_button.isEnabled()
        assert "History" in dialog.table.item(0, 3).text()
        assert last.audio_path.read_bytes() == b"RIFF-kept"
        [recording] = unfinished.list_recordings()
        assert _without_transcribed_recordings([recording], history, unfinished) == []
        assert not recording.path.exists()
    finally:
        dialog.close()
        controller.shutdown()


def _archive_capture(monkeypatch, controller, audio, ending):
    monkeypatch.setattr(
        FakeCapture, "save_wav", lambda _self, path, data: path.write_bytes(data)
    )
    if ending == "stop":
        _record(controller, audio)
        return
    controller._settings = replace(
        controller.settings, mode="streaming", engine="soniox"
    )
    controller.start_recording()
    capture = FakeCapture.instances[-1]
    capture._wav_bytes = audio
    assert controller._streaming_recording
    if ending == "live_provider_failure":
        controller._on_stream_runtime_failed(
            controller._stream_session_token, "Connection lost"
        )
    else:

        def stop_with_push_failure(*, drain):
            controller._stream_chunk_push_failure = (
                "Streaming chunk push failed: Connection lost"
            )
            return FakeCapture.stop(capture, drain=drain)

        monkeypatch.setattr(capture, "stop", stop_with_push_failure)
        controller.stop_recording()
    assert controller._last_failed_wav_bytes == audio


@pytest.mark.parametrize("unreadable", [False, True, "directory_scan"])
def test_managed_import_refuses_unverified_recovery_before_provider(
    monkeypatch, tmp_path, unreadable
):
    controller, _app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    last = controller._last_recording_store
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    changed_audio = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    state = last.save_recording(audio, keep_after_success=True)
    recording = _kept_recording(unfinished, changed_audio, state.recording_id)
    sources = []

    def transcribe(source, *_args):
        sources.append(source)
        return "Imported transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    if unreadable == "directory_scan":

        def refuse_listing():
            raise PermissionError("The unfinished recordings could not be listed")

        monkeypatch.setattr(unfinished, "list_recordings", refuse_listing)
    elif unreadable:

        def read_locked_recovery(*_args):
            raise PermissionError("The recording is temporarily locked")

        monkeypatch.setattr(
            controller, "_recording_matches_snapshot", read_locked_recovery
        )

    try:
        ok, error = controller.transcribe_audio_file(
            str(last.audio_path), expected_recording_id=state.recording_id
        )

        assert not ok
        assert "Resolve the unfinished recording" in error
        assert sources == []
        assert history.load() == []
        assert last.load().status == "captured"
        assert last.audio_path.read_bytes() == audio
        assert recording.path.read_bytes() == changed_audio
    finally:
        controller.shutdown()


def test_next_capture_keeps_previous_managed_audio_despite_a_recovery_id_conflict(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path, save_all_recordings=False
    )
    last = controller._last_recording_store
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    changed_audio = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    next_audio = pcm16_wav_bytes(b"\x00\x60" * 16000, 16000)
    state = last.save_recording(audio, keep_after_success=False, language_mode="de")
    existing = _kept_recording(unfinished, changed_audio, state.recording_id)

    try:
        _record(controller, next_audio)

        assert last.audio_path.read_bytes() == next_audio
        assert existing.path.read_bytes() == changed_audio
        [recovered] = [
            item for item in unfinished.list_recordings() if item != existing
        ]
        assert recovered.recording_id != existing.recording_id
        assert recovered.path.read_bytes() == audio
        assert recovered.language_mode == "de"
    finally:
        controller.shutdown()


def test_next_capture_keeps_a_legacy_managed_recording_unreadable_at_startup(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, save_all_recordings=False
    )
    last = controller._last_recording_store
    original = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    next_audio = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    last.audio_path.write_bytes(original)
    assert not last.state_path.exists()
    read_bytes = Path.read_bytes

    def refuse_initial_read(path):
        if path == last.audio_path:
            raise PermissionError("The old recording is temporarily locked")
        return read_bytes(path)

    try:
        with monkeypatch.context() as during_startup:
            during_startup.setattr(Path, "read_bytes", refuse_initial_read)
            problem = _adopt_recoverable_last_recording(last, history, unfinished)
        assert "could not be read" in problem
        assert not last.state_path.exists()

        _record(controller, next_audio)
        assert last.audio_path.read_bytes() == next_audio
        [kept] = unfinished.list_recordings()
        assert kept.path.read_bytes() == original
    finally:
        controller.shutdown()


def test_next_capture_keeps_a_canceled_partial_when_its_recovery_copy_failed(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        engine="soniox",
        mode="streaming",
        save_all_recordings=False,
    )
    monkeypatch.setattr(
        controller._stream_finalize_executor,
        "submit",
        lambda *_args: concurrent.futures.Future(),
    )
    last = controller._last_recording_store
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    next_audio = pcm16_wav_bytes(b"\x00\x60" * 16000, 16000)

    def refuse_recovery_access(*_args, **_kwargs):
        raise PermissionError("The unfinished recordings are temporarily unavailable")

    try:
        controller.start_recording()
        controller._stream_connect_done.result(timeout=5)
        controller._on_stream_partial_result(
            controller._stream_session_token, "Known incomplete text"
        )
        FakeCapture.instances[-1]._wav_bytes = audio
        controller.stop_recording()
        state = last.load()
        assert state is not None
        with monkeypatch.context() as during_cancel:
            during_cancel.setattr(unfinished, "list_recordings", refuse_recovery_access)
            during_cancel.setattr(unfinished, "save", refuse_recovery_access)
            controller.cancel_current_action()

        [entry] = history.load()
        assert entry.text == "Known incomplete text"
        assert not entry.source_audio_path
        assert last.audio_path.read_bytes() == audio

        controller._settings = replace(
            controller.settings, engine="local", mode="batch"
        )
        _record(controller, next_audio)
        assert last.audio_path.read_bytes() == next_audio
        recovered = unfinished.find(state.recording_id)
        assert recovered is not None
        assert recovered.path.read_bytes() == audio
    finally:
        controller.shutdown()


@pytest.fixture
def archived_capture_recovery(monkeypatch, tmp_path, request):
    archive = tmp_path / "recordings"
    settings = {
        "save_last_wav": False,
        "save_all_recordings": True,
        "recordings_dir": str(archive),
    }
    original, _app, *_stores = _controller(monkeypatch, tmp_path, **settings)
    audio = b"RIFF-archived-speech"
    try:
        _archive_capture(
            monkeypatch, original, audio, getattr(request, "param", "stop")
        )
    finally:
        original.shutdown()
        reset_transcription_shutdown_for_tests()

    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, **settings
    )
    last = controller._last_recording_store
    controller._executor = _DoneExecutor()
    dialog = _offer_unfinished_recordings(
        last_recording_store=last,
        history_store=history,
        unfinished_store=unfinished,
        transcribe=controller.transcribe_unfinished_recording,
        keep_dir=archive,
    )
    try:
        assert dialog is not None
        assert not last.audio_path.exists()
        [recovery] = unfinished.list_recordings()
        selection = last.selectable_recording(archive)
        assert selection is not None and selection.recording_id is None
        yield controller, app, dialog, recovery, selection.path, history, audio
    finally:
        if dialog is not None:
            dialog.close()
        controller.shutdown()


def _wait_for_archive_recovery_notice(app, dialog):
    deadline = time.monotonic() + 5
    while dialog._running and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert not dialog._running


@pytest.mark.parametrize("result", ["gap", "legacy_gap", "complete", "external_gap"])
def test_importing_an_archive_with_a_gap_preserves_its_audio(
    monkeypatch, tmp_path, result
):
    archive = tmp_path / "recordings"
    controller, _app, _overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        save_last_wav=False,
        save_all_recordings=True,
        recordings_dir=str(archive),
        recordings_max_count=1,
    )
    monkeypatch.setattr(FakeCapture, "save_wav", AudioCapture.save_wav)
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    try:
        token = _record(controller, audio)
        controller._on_transcription_ready_result(token, "first pass")
        last = controller._last_recording_store
        assert not last.audio_path.exists()
        assert unfinished.list_recordings() == []
        [archived] = archive.iterdir()
        if result == "legacy_gap":
            archived = archived.rename(archive / "recording_20261212_120000_000000.wav")
        selection = last.selectable_recording(archive)
        assert selection is not None and selection.path == archived
        assert selection.recording_id is None

        source = archived
        if result == "external_gap":
            source = tmp_path / archived.name
            source.write_bytes(audio)
        text = "second pass"
        if result != "complete":
            text += " [no text returned for 3:00-6:00]"
        controller._executor = _DoneExecutor()
        monkeypatch.setattr(controller, "_transcribe_import_worker", lambda *_: text)
        assert controller.transcribe_audio_file(str(source)) == (True, text)
        [entry] = [entry for entry in history.load() if entry.mode == "import"]
        assert archived.is_file()

        os.utime(archived, (1, 1))
        controller._executor = _DeferredExecutor()
        _record(controller, pcm16_wav_bytes(b"\x00\x40" * 16000, 16000))
        assert not archived.exists()
        retained = resolve_history_audio_path(entry, last)
        if result == "complete":
            assert retained is None
        else:
            assert retained is not None
            assert retained.read_bytes() == audio
            if result == "external_gap":
                assert retained == source
    finally:
        controller.shutdown()


def _start_archive_import_in_settings(controller, app, history, archived, selection):
    settings = SettingsDialog(
        settings_store=FakeSettingsStore(controller.settings),
        secret_store=SimpleNamespace(
            get_api_key=lambda _provider: None,
            get_api_key_source=lambda _provider: "none",
            has_api_key=lambda _provider: False,
        ),
        app_logger=None,
        controller=controller,
        last_recording_store=controller._last_recording_store,
    )
    settings._history_store = history
    try:
        settings.tabs.setCurrentWidget(settings._import_tab)
        settings.import_engine_combo.setCurrentIndex(
            settings.import_engine_combo.findData("local")
        )
        if selection == "use_last":
            settings.import_last_recording_button.click()
        else:
            settings.import_file_button.click()
            assert settings._import_file_dialog is not None
            settings._import_file_dialog.fileSelected.emit(str(archived))
        assert settings._selected_import_file_path == str(archived)
        assert settings.import_start_button.isEnabled()
        settings.import_start_button.click()
        deadline = time.monotonic() + 5
        while (
            settings._import_progress_started_at is not None
            and time.monotonic() < deadline
        ):
            app.processEvents()
            time.sleep(0.01)
        assert settings.import_result_label.text() == "Transcription finished."
    finally:
        settings.close()


@pytest.mark.parametrize(
    "archived_capture_recovery, selection",
    [("live_provider_failure", "use_last"), ("push_failure_during_stop", "picker")],
    indirect=["archived_capture_recovery"],
)
def test_archive_import_retires_recovery_after_streaming_failure(
    monkeypatch, archived_capture_recovery, selection
):
    controller, app, recovery_dialog, _recovery, archived, history, audio = (
        archived_capture_recovery
    )
    sources = []

    def transcribe(audio_source, *_args):
        sources.append(Path(audio_source).read_bytes())
        return "Imported transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    _start_archive_import_in_settings(controller, app, history, archived, selection)
    recovery_dialog.transcribe_all_button.click()
    _wait_for_archive_recovery_notice(app, recovery_dialog)
    assert sources == [audio]
    assert len(history.load()) == 1
    assert "History" in recovery_dialog.table.item(0, 3).text()


@pytest.mark.parametrize(
    "import_case",
    [
        "matching",
        "gap",
        "complete_with_changed_recovery",
        "gap_with_changed_recovery",
        "complete_with_unreadable_recovery",
        "gap_with_unreadable_recovery",
        "complete_with_unlisted_recovery",
        "gap_with_late_recovery_conflict",
        "replaced",
        "external",
        "legacy",
    ],
)
def test_archive_import_before_quit_resolves_only_the_matching_failed_capture(
    monkeypatch, tmp_path, import_case
):
    archive = tmp_path / "recordings"
    settings = {
        "save_last_wav": False,
        "save_all_recordings": True,
        "recordings_dir": str(archive),
    }
    controller, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, **settings
    )
    controller._executor = _DoneExecutor()
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    changed_audio = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    sources = []
    gap = import_case.startswith("gap")
    late_conflict = import_case == "gap_with_late_recovery_conflict"
    unreadable_recovery = import_case.endswith("with_unreadable_recovery")
    unlisted_recovery = import_case == "complete_with_unlisted_recovery"
    changed_recovery = (
        import_case.endswith("with_changed_recovery")
        or late_conflict
        or unreadable_recovery
        or unlisted_recovery
    )
    changed = None

    def transcribe(audio_source, *_args):
        nonlocal changed
        sources.append(
            audio_source
            if isinstance(audio_source, bytes)
            else Path(audio_source).read_bytes()
        )
        if len(sources) == 1 and gap:
            assert audio_source == audio
            if late_conflict:
                changed = _kept_recording(unfinished, changed_audio, state.recording_id)
            archived.write_bytes(b"RIFF-replaced-after-verification")
            return "Imported transcript [no text returned for 0:00-0:01]"
        return "Imported transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    try:
        _archive_capture(monkeypatch, controller, audio, "live_provider_failure")
        state = controller._last_recording_store.load()
        assert state.status == "failed"
        assert unfinished.list_recordings() == []
        [archived] = archive.glob("*.wav")
        assert state.recording_id in archived.name
        if changed_recovery and not late_conflict:
            changed = _kept_recording(unfinished, changed_audio, state.recording_id)
            if unreadable_recovery:
                match_recording = controller._recording_matches_snapshot

                def match_or_locked(path, snapshot):
                    if path == changed.path:
                        raise PermissionError("The recording is temporarily locked")
                    return match_recording(path, snapshot)

                monkeypatch.setattr(
                    controller, "_recording_matches_snapshot", match_or_locked
                )
        elif import_case == "replaced":
            archived.write_bytes(b"RIFF-replaced")
        elif import_case == "external":
            archived = tmp_path / archived.name
            archived.write_bytes(audio)
        elif import_case == "legacy":
            archived = archive / "recording_20260101_010000_000000.wav"
            archived.write_bytes(audio)
        selected_audio = archived.read_bytes()
        with monkeypatch.context() as during_import:
            if unlisted_recovery:

                def refuse_listing():
                    raise PermissionError(
                        "The unfinished recordings could not be listed"
                    )

                during_import.setattr(unfinished, "list_recordings", refuse_listing)
            _start_archive_import_in_settings(
                controller, app, history, archived, "picker"
            )
        # Resolving the archive retires only that failure.
        resolved = import_case == "matching" or gap or changed_recovery
        assert controller.quit_pending_work().failed == (0 if resolved else 1)
    finally:
        controller.shutdown()
        reset_transcription_shutdown_for_tests()

    restarted, app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, **settings
    )
    restarted._executor = _DoneExecutor()
    monkeypatch.setattr(restarted, "_transcribe_import_worker", transcribe)
    dialog = _offer_unfinished_recordings(
        last_recording_store=restarted._last_recording_store,
        history_store=history,
        unfinished_store=unfinished,
        transcribe=restarted.transcribe_unfinished_recording,
        keep_dir=archive,
    )
    try:
        if import_case == "matching" or gap or changed_recovery:
            assert sources == [selected_audio]
            [entry] = history.load()
            assert entry.source_recording_id == (
                "" if changed_recovery else state.recording_id
            )
            if gap:
                assert Path(entry.source_audio_path).parent == unfinished.directory
                assert Path(entry.source_audio_path).read_bytes() == selected_audio
            else:
                assert Path(entry.source_audio_path) == archived
            if changed_recovery:
                assert changed is not None
                assert changed.path.is_file()
                assert changed.path.read_bytes() == changed_audio
                assert dialog is not None
                dialog.transcribe_all_button.click()
                _wait_for_archive_recovery_notice(app, dialog)
                assert sources == [selected_audio, changed_audio]
                assert len(history.load()) == 2
            elif gap:
                assert dialog is None
            else:
                assert dialog is None
                # A deliberate re-import stays available.
                _start_archive_import_in_settings(
                    restarted, app, history, archived, "picker"
                )
                assert sources == [selected_audio, selected_audio]
        else:
            assert dialog is not None
            [entry] = history.load()
            assert entry.source_recording_id == ""
            dialog.transcribe_all_button.click()
            _wait_for_archive_recovery_notice(app, dialog)
            assert sources == [selected_audio, audio]
    finally:
        if dialog is not None:
            dialog.close()
        restarted.shutdown()


@pytest.mark.parametrize("suffix", ["", "-2"])
def test_archive_import_preserves_other_audio_using_the_same_original_id(
    monkeypatch, archived_capture_recovery, suffix
):
    controller, _app, _dialog, recovery, archived, history, audio = (
        archived_capture_recovery
    )
    unfinished = controller._unfinished_recording_store
    recording_id = recovery.recording_id
    if suffix:
        renamed = recovery.path.name.replace(recording_id, f"{recording_id}{suffix}")
        recovery.path.rename(recovery.path.with_name(renamed))
    other_audio = b"RIFF-unrelated-speech"
    other = unfinished.directory / f"unfinished_20990101_000000_{recording_id}.wav"
    other.write_bytes(other_audio)
    submitted = []

    def transcribe(source, *_args):
        submitted.append(Path(source).read_bytes())
        return "Imported transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    assert controller.transcribe_audio_file(str(archived)) == (
        True,
        "Imported transcript",
    )
    [entry] = history.load()
    assert entry.source_recording_id == (f"{recording_id}{suffix}" if suffix else "")
    offered = _without_transcribed_recordings(
        unfinished.list_recordings(), history, unfinished
    )
    assert other in {item.path for item in offered}
    assert other.read_bytes() == other_audio
    assert archived.read_bytes() == audio
    assert submitted == [audio]
    assert [item.path for item in offered] == [other]


@pytest.mark.parametrize("archive_match", ["managed", "recovery"])
def test_completed_archive_import_keeps_text_without_linking_replaced_audio(
    monkeypatch, tmp_path, archive_match
):
    archive = tmp_path / "recordings"
    controller, _app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, recordings_dir=str(archive)
    )
    controller._executor = _DoneExecutor()
    last = controller._last_recording_store
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    replacement = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    state = last.save_recording(audio, keep_after_success=False)
    archive.mkdir(exist_ok=True)
    archived = archive / f"recording_20261217_120000_000000_{state.recording_id}.wav"
    archived.write_bytes(audio)
    if archive_match == "recovery":
        _kept_recording(unfinished, audio, state.recording_id)
        last.mark_completed(expected_recording_id=state.recording_id)
        assert not last.audio_path.exists()

    def transcribe(source, *_args):
        assert (
            source if isinstance(source, bytes) else Path(source).read_bytes()
        ) == audio
        archived.write_bytes(replacement)
        return "Original transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    try:
        assert controller.transcribe_audio_file(str(archived)) == (
            True,
            "Original transcript",
        )
        [entry] = history.load()
        assert entry.text == "Original transcript"
        assert archived.read_bytes() == replacement
        if entry.source_audio_path:
            assert Path(entry.source_audio_path).read_bytes() == audio
        else:
            assert not entry.source_recording_id
            candidates = [
                last.audio_path,
                *(item.path for item in unfinished.list_recordings()),
            ]
            assert any(
                item.is_file() and item.read_bytes() == audio for item in candidates
            )
    finally:
        controller.shutdown()


@pytest.mark.parametrize("result", ["gap", "complete"])
def test_managed_import_does_not_link_or_remove_a_replaced_recovery_wav(
    monkeypatch, tmp_path, result
):
    controller, _app, _overlay, unfinished, history = _controller(monkeypatch, tmp_path)
    controller._executor = _DoneExecutor()
    last = controller._last_recording_store
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    replacement = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    state = last.save_recording(audio, keep_after_success=False)
    if result == "gap":
        _kept_recording(unfinished, audio, state.recording_id)
    result_text = "Original transcript"
    if result == "gap":
        result_text += " [no text returned for 0:00-0:01]"
    replaced_paths = []

    def transcribe(source, *_args):
        assert source == audio
        [copy] = unfinished.find_all(state.recording_id)
        replaced_paths.append(copy.path)
        copy.path.write_bytes(replacement)
        return result_text

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    try:
        assert controller.transcribe_audio_file(str(last.audio_path)) == (
            True,
            result_text,
        )
        [replaced] = replaced_paths
        [entry] = history.load()
        assert not entry.source_recording_id
        assert replaced.read_bytes() == replacement
        if result == "gap":
            assert Path(entry.source_audio_path).read_bytes() == audio
        else:
            assert not entry.source_audio_path
        offered = _without_transcribed_recordings(
            unfinished.list_recordings(), history, unfinished
        )
        assert [item.path for item in offered] == [replaced]
    finally:
        controller.shutdown()


@pytest.mark.parametrize(
    ("import_case", "resolves_recovery"),
    [
        ("archive", True),
        ("archive_with_gap", True),
        ("changed_archive", False),
        ("other_folder", False),
        ("legacy_archive", False),
    ],
)
def test_archive_import_associates_only_verified_capture_with_open_recovery(
    monkeypatch, tmp_path, archived_capture_recovery, import_case, resolves_recovery
):
    controller, app, dialog, recovery, archived, history, audio = (
        archived_capture_recovery
    )
    sources = []
    result = "Imported transcript"
    if import_case == "archive_with_gap":
        result += " [no text returned for 0:00-0:01]"

    def transcribe(audio_source, *_args):
        sources.append(Path(audio_source).read_bytes())
        return result if len(sources) == 1 else "Next transcript"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    chosen = archived
    if import_case == "changed_archive":
        archived.write_bytes(b"RIFF-replaced-speech")
    elif import_case == "other_folder":
        chosen = tmp_path / archived.name
        chosen.write_bytes(audio)
    elif import_case == "legacy_archive":
        chosen = archived.parent / "recording_20260101_010000_000000.wav"
        chosen.write_bytes(audio)

    assert controller.transcribe_audio_file(str(chosen)) == (True, result)
    [imported] = history.load()
    expected_sources = [chosen.read_bytes()]
    if not resolves_recovery:
        expected_sources.append(audio)
    dialog.transcribe_all_button.click()
    _wait_for_archive_recovery_notice(app, dialog)
    assert sources == expected_sources
    assert len(history.load()) == len(expected_sources)
    assert imported.source_recording_id == (
        recovery.recording_id if resolves_recovery else ""
    )
    assert not dialog.transcribe_all_button.isEnabled()
    assert "History" in dialog.table.item(0, 3).text()
    assert archived.is_file()

    if import_case == "archive":
        assert controller.transcribe_audio_file(str(archived)) == (
            True,
            "Next transcript",
        )
        assert sources == [audio, audio]
        assert len(history.load()) == 2
    elif import_case == "archive_with_gap":
        assert Path(imported.source_audio_path) == recovery.path
        newer = archived.parent / "recording_20260101_020000_000000.wav"
        newer.write_bytes(b"RIFF-newer")
        os.utime(archived, (1, 1))
        controller._prune_recordings(str(archived.parent), 1)
        assert not archived.exists()
        assert recovery.path.read_bytes() == audio


@pytest.mark.parametrize("archive_first", [True, False])
def test_archive_import_and_recovery_reserve_the_same_capture(
    monkeypatch, archived_capture_recovery, archive_first
):
    controller, app, dialog, _recovery, archived, history, audio = (
        archived_capture_recovery
    )
    entered = threading.Event()
    finish = threading.Event()
    sources = []
    imported = []

    def transcribe(audio_source, *_args):
        sources.append(Path(audio_source).read_bytes())
        if len(sources) == 1:
            entered.set()
            assert finish.wait(5)
        return "Transcribed audio"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
    worker = threading.Thread(
        target=lambda: imported.append(controller.transcribe_audio_file(str(archived)))
    )

    try:
        if archive_first:
            worker.start()
        else:
            dialog.transcribe_all_button.click()
        assert entered.wait(5)
        if archive_first:
            dialog.transcribe_all_button.click()
            _wait_for_archive_recovery_notice(app, dialog)
            assert "in use" in dialog.table.item(0, 3).text()
        else:
            ok, detail = controller.transcribe_audio_file(str(archived))
            assert not ok and "in use" in detail
    finally:
        finish.set()
        if archive_first:
            worker.join(5)
        _wait_for_archive_recovery_notice(app, dialog)
    assert sources == [audio]
    assert len(history.load()) == 1
    if archive_first:
        assert imported == [(True, "Transcribed audio")]
        dialog.transcribe_all_button.click()
        _wait_for_archive_recovery_notice(app, dialog)
        assert sources == [audio]
        assert "History" in dialog.table.item(0, 3).text()


@pytest.mark.parametrize("alias", [False, True], ids=["canonical", "alias"])
def test_archive_import_holds_audio_through_a_concurrent_prune(
    monkeypatch, tmp_path, alias
):
    physical_archive = tmp_path / "physical"
    physical_archive.mkdir()
    archive = physical_archive
    if alias:
        archive = tmp_path / "archive"
        create_directory_alias(archive, physical_archive)
    controller, _app, _overlay, _unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        save_last_wav=False,
        save_all_recordings=True,
        recordings_dir=str(archive),
        recordings_max_count=1,
    )
    monkeypatch.setattr(FakeCapture, "save_wav", AudioCapture.save_wav)
    entered = threading.Event()
    finish = threading.Event()
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    newer_audio = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    gap_text = "second pass [no text returned for 3:00-6:00]"

    def transcribe(source, *_args):
        assert Path(source).read_bytes() == audio
        entered.set()
        assert finish.wait(5)
        return gap_text

    try:
        token = _record(controller, audio)
        controller._on_transcription_ready_result(token, "first pass")
        [archived] = physical_archive.iterdir()
        os.utime(archived, (1, 1))
        controller._executor = _DoneExecutor()
        monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as caller:
            imported = caller.submit(controller.transcribe_audio_file, str(archived))
            try:
                assert entered.wait(5)
                controller._executor = _DeferredExecutor()
                _record(controller, newer_audio)
            finally:
                finish.set()
            assert imported.result(timeout=5) == (True, gap_text)

        assert archived.is_file()
        [entry] = [entry for entry in history.load() if entry.mode == "import"]
        controller._prune_recordings(str(archive), 1)
        assert not archived.exists()
        retained = resolve_history_audio_path(entry, controller._last_recording_store)
        assert retained is not None
        assert retained.read_bytes() == audio
    finally:
        controller.shutdown()


def test_quit_verifies_the_recovery_file_again_before_releasing_audio(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    token = _record(controller, b"RIFF-one")
    _record(controller, b"RIFF-two")
    original_id = controller._jobs[token].source_recording_id
    copy = controller._secured_recordings[original_id]
    copy.write_bytes(b"RIFF-other")

    controller.shutdown()

    assert copy.read_bytes() == b"RIFF-other"
    assert sorted(item.path.read_bytes() for item in unfinished.list_recordings()) == [
        b"RIFF-one",
        b"RIFF-other",
        b"RIFF-two",
    ]


def test_quit_keeps_open_capture_if_recovery_cannot_be_listed(monkeypatch, tmp_path):
    controller, _app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = b"RIFF-live"
    with monkeypatch.context() as patch:

        def blocked():
            raise PermissionError("cannot list recovery files")

        patch.setattr(unfinished, "list_recordings", blocked)
        controller.shutdown()

    assert [item.path.read_bytes() for item in unfinished.list_recordings()] == [
        b"RIFF-live"
    ]


def test_quit_after_all_words_removed_retires_the_temporary_copy(monkeypatch, tmp_path):
    from stt_app.personal_corrections import format_corrections

    controller, _app, _overlay, unfinished, history = _controller(
        monkeypatch, tmp_path, personal_corrections=format_corrections({"Ähm": ""})
    )
    monkeypatch.setattr(
        FakeStreamingTranscriber, "transcribe_batch", lambda *_a: "Ähm."
    )
    first = _record(controller, b"RIFF-first")
    _record(controller, b"RIFF-second")
    fn, args, kwargs = controller._executor.calls[0]
    worker = threading.Thread(target=fn, args=args, kwargs=kwargs)
    worker.start()
    worker.join(5)
    assert not worker.is_alive()
    assert controller._jobs[first].corrections_removed_all
    controller.shutdown()

    assert not history.load()
    assert [item.path.read_bytes() for item in unfinished.list_recordings()] == [
        b"RIFF-second"
    ]


def test_quit_retries_a_transient_recovery_publication_failure(monkeypatch, tmp_path):
    import stt_app.unfinished_recordings as recovery

    controller, _app, _overlay, unfinished, _history = _controller(
        monkeypatch, tmp_path
    )
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = b"RIFF-write"
    original = recovery.publish_new_file
    attempts = []

    def fail_once(staged, path):
        attempts.append(path)
        if len(attempts) == 1:
            raise PermissionError("temporarily locked")
        original(staged, path)

    monkeypatch.setattr(recovery, "publish_new_file", fail_once)
    controller.shutdown()
    assert len(attempts) == 2
    assert [item.path.read_bytes() for item in unfinished.list_recordings()] == [
        b"RIFF-write"
    ]


@pytest.mark.parametrize(
    "selected", ["older", "newest", "older_replaced", "before_gui"]
)
def test_archive_import_retires_only_the_verified_failure(
    monkeypatch, tmp_path, selected
):
    archive = tmp_path / "recordings"
    controller, _app, overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        save_all_recordings=True,
        save_last_wav=False,
        recordings_dir=str(archive),
    )
    controller._executor = _DoneExecutor()
    last = controller._last_recording_store
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    try:
        # Even identical speech under two IDs must stay independently retryable.
        _archive_capture(monkeypatch, controller, audio, "live_provider_failure")
        first = last.load().recording_id
        _archive_capture(monkeypatch, controller, audio, "live_provider_failure")
        second = last.load().recording_id
        assert first != second and controller.quit_pending_work().failed == 2
        imported, remaining = (
            (first, second) if selected != "newest" else (second, first)
        )
        [path] = archive.glob(f"*_{imported}.wav")

        def transcribe(*_args):
            if selected == "older_replaced":
                path.write_bytes(b"RIFF-replacement")
            return "Imported"

        monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
        if selected == "before_gui":
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(controller.transcribe_audio_file, str(path))
                assert future.result(timeout=5) == (True, "Imported")
            path.write_bytes(b"RIFF-replacement")
        else:
            assert controller.transcribe_audio_file(str(path)) == (True, "Imported")
        assert controller.quit_pending_work().failed == 1
        assert controller._last_failed_recording_id == remaining
        assert controller._last_failed_wav_bytes == audio
        if selected in ("older_replaced", "before_gui"):
            [entry] = history.load()
            if selected == "older_replaced":
                assert not entry.source_recording_id and not entry.source_audio_path
            assert unfinished.find(first).path.read_bytes() == audio
            assert path.read_bytes() == b"RIFF-replacement"
            return
        assert history.load()[0].source_recording_id == imported
        if selected == "newest":
            assert not last.audio_path.exists()
            assert overlay.retry_retired
        else:
            assert last.load().recording_id == second
            assert not overlay.retry_retired
        # The imported archive can rotate out without reviving that failure.
        path.unlink()
        controller._keep_previous_managed_recording()
        assert {item.recording_id for item in unfinished.list_recordings()} == {
            remaining
        }
    finally:
        controller.shutdown()


def test_live_failure_recovery_is_separate_from_the_linked_partial(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, unfinished, history = _controller(
        monkeypatch,
        tmp_path,
        save_all_recordings=False,
        save_last_wav=False,
        mode="streaming",
        engine="soniox",
    )
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    try:
        controller.start_recording()
        FakeCapture.instances[-1]._wav_bytes = audio
        controller._stream_text_state.live_text = "partial words"
        controller._on_stream_runtime_failed(
            controller._stream_session_token, "Lost stream"
        )
    finally:
        controller.shutdown()
    [partial] = history.load()
    [offered] = _without_transcribed_recordings(
        unfinished.list_recordings(), history, unfinished
    )
    assert offered.path.read_bytes() == audio
    unfinished.discard(offered)
    assert Path(partial.source_audio_path).read_bytes() == audio


def test_retry_cannot_resubmit_an_import_in_progress_or_just_completed(
    monkeypatch, tmp_path
):
    archive = tmp_path / "recordings"
    controller, _app, overlay, _unfinished, history = _controller(
        monkeypatch, tmp_path, save_all_recordings=True, recordings_dir=str(archive)
    )
    controller._executor = _DoneExecutor()
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    started = threading.Event()
    release = threading.Event()
    requests = []
    errors = []
    controller.busy_overlay_error.connect(errors.append)

    def transcribe(*_args):
        started.set()
        assert release.wait(5)
        return "Imported"

    try:
        _archive_capture(monkeypatch, controller, audio, "live_provider_failure")
        [path] = archive.glob("*.wav")
        monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
        monkeypatch.setattr(
            controller,
            "_submit_batch_transcription",
            lambda *args, **kw: requests.append(args),
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(controller.transcribe_audio_file, str(path))
            try:
                assert started.wait(5)
                assert not controller.retry_last_transcription()
                assert "already" in errors[-1] and not requests
            finally:
                release.set()
            assert future.result(timeout=5) == (True, "Imported")
        # No processEvents here. The success signal is still queued.
        assert not controller.retry_last_transcription()
        assert not requests and overlay.retry_retired
        assert not controller.quit_pending_work().failed
        assert len(history.load()) == 1
    finally:
        controller.shutdown()


@pytest.mark.parametrize("first", ["retry", "archive"])
def test_retry_and_import_exclude_each_other_before_the_provider(
    monkeypatch, tmp_path, first, caplog
):
    archive = tmp_path / "recordings"
    controller, _app, _overlay, _unfinished, history = _controller(
        monkeypatch, tmp_path, save_all_recordings=True, recordings_dir=str(archive)
    )
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def transcribe(*_args):
        calls.append("import")
        return "Imported"

    try:
        _archive_capture(monkeypatch, controller, audio, "live_provider_failure")
        [path] = archive.glob("*.wav")
        monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
        if first == "retry":
            assert controller.retry_last_transcription()
            token = controller._active_request_token
            controller._executor = _DoneExecutor()
            ok, reason = controller.transcribe_audio_file(str(path))
            assert not ok and "in use" in reason and not calls
            assert "Failed to transcribe imported file" not in caplog.text
            controller._on_transcription_failed("Retry failed", request_token=token)
            # A completed Retry cannot lock out a subsequent deliberate import.
            assert controller.transcribe_audio_file(str(path)) == (True, "Imported")
        else:
            controller._executor = _DoneExecutor()
            match = controller._matching_archive_managed_snapshot

            def during_check(*args):
                started.set()
                assert release.wait(5)
                return match(*args)

            monkeypatch.setattr(
                controller, "_matching_archive_managed_snapshot", during_check
            )
            monkeypatch.setattr(
                controller,
                "_submit_batch_transcription",
                lambda *_a, **_kw: calls.append("retry"),
            )
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(controller.transcribe_audio_file, str(path))
                try:
                    assert started.wait(5)
                    assert not controller.retry_last_transcription()
                finally:
                    release.set()
                assert future.result(timeout=5) == (True, "Imported")
        assert calls == ["import"] and len(history.load()) == 1
    finally:
        controller.shutdown()


def test_capture_during_archive_import_does_not_revive_a_completed_failure(
    monkeypatch, tmp_path
):
    archive = tmp_path / "recordings"
    controller, _app, _overlay, unfinished, _history = _controller(
        monkeypatch,
        tmp_path,
        save_all_recordings=True,
        save_last_wav=False,
        recordings_dir=str(archive),
        recordings_max_count=1,
    )
    audio = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    other = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    started = threading.Event()
    release = threading.Event()

    def transcribe(*_args):
        started.set()
        assert release.wait(8)
        return "Imported"

    try:
        controller._executor = _DoneExecutor()
        _archive_capture(monkeypatch, controller, audio, "live_provider_failure")
        [path] = archive.glob("*.wav")
        first = controller._last_failed_recording_id
        monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(controller.transcribe_audio_file, str(path))
            try:
                assert started.wait(5)
                _archive_capture(
                    monkeypatch, controller, other, "live_provider_failure"
                )
                assert unfinished.find(first)
            finally:
                release.set()
            assert future.result(timeout=5) == (True, "Imported")
        assert controller.quit_pending_work().failed == 1
        assert controller._last_failed_wav_bytes == other
        assert unfinished.find(first) is None
        assert first not in controller._secured_recordings
    finally:
        controller.shutdown()


def test_import_preserves_a_replaced_managed_wav(monkeypatch, tmp_path):
    controller, _app, _overlay, _unfinished, history = _controller(
        monkeypatch, tmp_path
    )
    controller._executor = _DoneExecutor()
    last = controller._last_recording_store
    original = pcm16_wav_bytes(b"\x00\x20" * 16000, 16000)
    other = pcm16_wav_bytes(b"\x00\x40" * 16000, 16000)
    state = last.save_recording(original, keep_after_success=False)

    def transcribe(source, *_args):
        assert source == original
        last.audio_path.write_bytes(other)
        return "Imported"

    try:
        monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)
        assert controller.transcribe_audio_file(
            str(last.audio_path), expected_recording_id=state.recording_id
        ) == (True, "Imported")
        assert last.audio_path.read_bytes() == other
        assert history.load()[0].source_recording_id == ""
    finally:
        controller.shutdown()
