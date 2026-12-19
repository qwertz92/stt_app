"""Tests for the concurrent-transcription modes and cooperative cancel.

These exercise the controller's per-job delivery and abort handling without
real worker threads by swapping in a deferred executor and driving the result
signals directly.
"""

import logging
import os
import re
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import (
    FakeCapture,
    FakeCaptureFails,
    FakeLastRecordingStore,
    FakeOverlay,
    FakeSettingsStore,
    FakeStreamingTranscriber,
    FakeTextInserter,
    FakeWindowFocusHelper,
    make_controller,
)
from PySide6 import QtCore
from speech_fixtures import (
    after_a_pause,
    at_peak_level,
    concat,
    key_clack,
    low_thump,
    room_tone,
    speech_excerpts,
    typing,
    wav_bytes,
)

import stt_app.main as main_module
from stt_app import clipboard_copy
from stt_app.app_paths import ARCHIVED_RECORDING_NAME_RE, KEPT_RECORDING_NAME_RE
from stt_app.config import (
    CLIPBOARD_RESTORE_DELAY_S,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    FALLBACK_HOTKEY,
    NEMOTRON_MODEL_SIZE,
    OVERLAY_ERROR_ACTION_INSERT,
    QUEUE_ROW_KIND_TRANSCRIPTION,
    QUEUE_ROW_KIND_UNDELIVERED,
    SILENCE_GATE_THRESHOLD_MIN,
)
from stt_app.controller import _join_transcripts
from stt_app.history_audio import resolve_history_audio_path
from stt_app.settings_store import AppSettings
from stt_app.text_inserter import TextInsertionError, TextMayHaveBeenPastedError
from stt_app.transcriber.base import IncompleteStreamError, TranscriptionError
from stt_app.transcript_history import TranscriptHistoryStore
from stt_app.vad import measure_peak_windowed_rms


class DeferredExecutor:
    """Captures submitted work without running it."""

    def __init__(self):
        self.calls = []

    def submit(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))
        return

    def shutdown(self, wait=False, cancel_futures=False):
        pass


def _make_queue_controller(
    monkeypatch,
    tmp_path,
    *,
    mode,
    inserter=None,
    silence_gate_enabled=False,
    **settings_overrides,
):
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _s, **kw: FakeStreamingTranscriber(),
    )
    FakeCapture.instances = []
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
        concurrent_transcription_mode=mode,
        # A faster-whisper size explicitly: several of these tests switch to
        # streaming, and the default local model is batch-only.
        model_size="small",
        # These tests drive the queue with synthetic silent audio, which the
        # silence gate would (correctly) refuse to transcribe.
        silence_gate_enabled=silence_gate_enabled,
        **settings_overrides,
    )
    overlay = FakeOverlay()
    inserter = inserter if inserter is not None else FakeTextInserter()
    focus = FakeWindowFocusHelper()
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=overlay,
        text_inserter=inserter,
        window_focus_helper=focus,
        history_store=history_store,
        logger=logging.getLogger("test.controller.queue"),
    )
    controller._executor = DeferredExecutor()
    return controller, app, overlay, inserter, focus, history_store


def _record_and_stop(controller):
    controller.start_recording()
    controller.stop_recording()
    return controller._active_request_token


class PacedTextInserter(FakeTextInserter):
    """A fake inserter that answers the paste pace the way `TextInserter` does.

    It keeps its own clock: a test moves `now`, and every paste that returns
    records its keystroke time. `paste_pace_remaining_s` is written out here
    rather than borrowed from `TextInserter`, so these tests pin the
    controller's half of the contract and nothing of the inserter's.
    """

    def __init__(self):
        super().__init__()
        self.now = 1000.0
        self.last_keystroke_at = None
        self.paste_times = []

    def insert_text_with_options(
        self,
        text,
        target_hwnd=None,
        paste_mode="auto",
        restore_clipboard=True,
        **_kwargs,
    ):
        result = super().insert_text_with_options(
            text,
            target_hwnd=target_hwnd,
            paste_mode=paste_mode,
            restore_clipboard=restore_clipboard,
        )
        self.paste_times.append(self.now)
        self.last_keystroke_at = self.now
        return result

    def paste_pace_remaining_s(self):
        if self.last_keystroke_at is None:
            return 0.0
        elapsed = self.now - self.last_keystroke_at
        return max(0.0, CLIPBOARD_RESTORE_DELAY_S - elapsed)


def test_queue_overlay_lists_running_job(monkeypatch, tmp_path):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    token_a = _record_and_stop(controller)
    assert len(overlay.queue_updates[-1]) == 1
    assert overlay.queue_updates[-1][0][0] == token_a
    assert overlay.queue_updates[-1][0][1].startswith("#1 · ")
    assert overlay.queue_updates[-1][0][1].endswith("local · small")
    controller.shutdown()
    _ = app


def test_stop_recording_reveals_overlay_on_hotkey_press(monkeypatch, tmp_path):
    """Stopping a recording surfaces the (floating) overlay immediately.

    The overlay is brought forward on the stop press itself — via the same
    non-activating reveal used on start — so a floating overlay sitting behind
    other windows shows the new Processing state right away instead of only
    after the transcript finishes.
    """
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    controller.start_recording()
    reveals_after_start = overlay.reveal_calls
    assert reveals_after_start >= 1

    controller.stop_recording()

    # Stopping adds its own reveal (not only the later result reveal), and the
    # overlay is in the Processing state the reveal makes visible.
    assert overlay.reveal_calls == reveals_after_start + 1
    assert overlay.states[-1] == ("Processing", "Transcribing audio...")
    controller.shutdown()
    _ = app


def test_insert_mode_keeps_and_inserts_background_result(monkeypatch, tmp_path):
    controller, app, overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    # Move focus so the next recording captures a different target window.
    focus.captured = 111
    focus.captured_focus = 222
    focus.captured_caret = 333

    controller.start_recording()  # new recording supersedes A in insert mode
    assert controller._audio_capture is not None

    controller._on_transcription_ready("transcript A", request_token=token_a)

    assert [e.text for e in history.load()] == ["transcript A"]
    assert inserter.calls == []
    assert overlay.states[-1][0] == "Listening"
    assert overlay.queue_updates[-1][0][0] == token_a
    assert "Pending insert" in overlay.queue_updates[-1][0][1]
    assert controller._active_request_token is None

    controller.stop_recording()
    token_b = controller._active_request_token

    assert inserter.calls == []
    assert controller._jobs[token_a].insertion_deferred is True

    controller._on_transcription_ready("transcript B", request_token=token_b)

    # Inserted into each recording's captured target in token order.
    assert inserter.calls == [
        ("transcript A", 321, "auto"),
        ("transcript B", 333, "auto"),
    ]
    controller.shutdown()
    _ = app


def test_start_recording_keeps_new_target_when_old_result_arrives_during_start(
    monkeypatch,
    tmp_path,
):
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    focus.captured = 111
    focus.captured_focus = 222
    focus.captured_caret = 333
    focus.current = 111
    focus.current_focus = 222
    focus.current_caret = 333

    def restore_target_window(hwnd):
        focus.restore_calls.append(hwnd)
        if hwnd == 987:
            focus.captured = 987
            focus.captured_focus = 654
            focus.captured_caret = 321
            focus.current = 987
            focus.current_focus = 654
            focus.current_caret = 321
        elif hwnd == 111:
            focus.captured = 111
            focus.captured_focus = 222
            focus.captured_caret = 333
            focus.current = 111
            focus.current_focus = 222
            focus.current_caret = 333
        return True

    focus.restore_target_window = restore_target_window
    processed = {"done": False}

    def process_events(*_args):
        if processed["done"]:
            return
        processed["done"] = True
        controller._on_transcription_ready("transcript A", request_token=token_a)
        assert inserter.calls == []
        assert focus.restore_calls == []

    monkeypatch.setattr(QtCore.QCoreApplication, "processEvents", process_events)

    controller.start_recording()

    assert inserter.calls == []
    assert [job.token for job, _text in controller._deferred_background_results] == [
        token_a
    ]
    assert controller._jobs[token_a].insertion_deferred is True
    assert focus.restore_calls == []
    assert controller._target_window_handle == 111
    assert controller._target_focus_signature == (111, 222, 333)

    controller.stop_recording()
    token_b = controller._active_request_token

    assert inserter.calls == []
    assert focus.restore_calls == []

    controller._on_transcription_ready("transcript B", request_token=token_b)

    assert inserter.calls == [
        ("transcript A", 321, "auto"),
        ("transcript B", 333, "auto"),
    ]
    assert focus.restore_calls == [987, 111]
    controller.shutdown()
    _ = app


def test_background_insert_waits_until_active_recording_stops(
    monkeypatch,
    tmp_path,
):
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()

    controller._on_transcription_ready("transcript A", request_token=token_a)

    assert [e.text for e in history.load()] == ["transcript A"]
    assert inserter.calls == []
    assert controller._deferred_background_results
    assert overlay.queue_updates[-1][0][0] == token_a
    assert "Pending insert" in overlay.queue_updates[-1][0][1]
    assert overlay.states[-1][0] == "Listening"

    controller.stop_recording()
    token_b = controller._active_request_token

    assert inserter.calls == []
    assert controller._deferred_background_results
    assert token_a in controller._jobs

    controller._on_transcription_ready("transcript B", request_token=token_b)

    # One paste for both: B's own paste used to follow A's within the same
    # call, i.e. a second clipboard write while the target may not yet have
    # read the first one.
    assert inserter.calls == [("transcript A transcript B", 321, "auto")]
    assert controller._deferred_background_results == []
    assert token_a not in controller._jobs
    assert token_b not in controller._jobs
    controller.shutdown()
    _ = app


def test_cancel_deferred_background_insert_drops_pending_paste(
    monkeypatch,
    tmp_path,
):
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)

    assert controller._deferred_background_results
    controller.cancel_queued_transcription(token_a)

    assert controller._deferred_background_results == []
    assert token_a not in controller._jobs
    assert overlay.queue_updates[-1] == []
    assert [e.text for e in history.load()] == ["transcript A"]

    controller.stop_recording()

    assert inserter.calls == []
    controller.shutdown()
    _ = app


def test_hotkey_during_recording_start_stops_after_start(
    monkeypatch,
    tmp_path,
):
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    single_shots = []

    def run_single_shot(_msec, callback):
        single_shots.append(callback)
        callback()

    processed = {"done": False}

    def process_events(*_args):
        if processed["done"]:
            return
        processed["done"] = True
        controller.toggle_recording()

    monkeypatch.setattr(QtCore.QCoreApplication, "processEvents", process_events)
    monkeypatch.setattr(QtCore.QTimer, "singleShot", run_single_shot)

    controller.toggle_recording()

    assert len(FakeCapture.instances) == 1
    assert FakeCapture.instances[0].stopped is True
    assert controller._audio_capture is None
    assert controller._active_request_token is not None
    assert len(controller._executor.calls) == 1
    assert single_shots
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("mode", ["history", "cancel"])
def test_background_unsaved_result_stays_copyable_without_paste(
    monkeypatch, tmp_path, mode
):
    from stt_app import main

    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode=mode
    )
    copied = []
    notices = []
    tray = SimpleNamespace(showMessage=lambda *args: notices.append(args))
    main._connect_tray_notifications(tray, controller)
    monkeypatch.setattr(
        main, "copy_text", lambda text: copied.append(text) or len(copied) == 2
    )
    monkeypatch.setattr(history, "add_entry", lambda *_: False)
    try:
        token = _record_and_stop(controller)
        controller.start_recording()
        screen = list(overlay.states)
        controller._on_transcription_ready("exact <b>text</b>", request_token=token)
        app.processEvents()
        assert history.load() == [] and not inserter.calls
        assert overlay.states == screen
        assert controller.quit_pending_work().has_unsaved_transcripts
        dialog = tray._unsaved_dialogs[token]
        assert dialog.isVisible() and not dialog.isModal()
        assert dialog.text_view.toPlainText() == "exact <b>text</b>"
        assert notices and "exact" not in notices[-1][1]
        assert not controller._repaste_rows()
        dialog.copy_button.click()
        assert dialog.isVisible() and "failed" in dialog.status.text().lower()
        dialog.copy_button.click()
        assert copied == ["exact <b>text</b>"] * 2
        dialog.close()
        assert not controller.quit_pending_work().has_unsaved_transcripts
        assert not tray._unsaved_dialogs
    finally:
        for dialog in list(getattr(tray, "_unsaved_dialogs", {}).values()):
            dialog.close()
        controller.shutdown()


def test_history_mode_keeps_but_does_not_insert(monkeypatch, tmp_path):
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="history"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    assert controller._jobs[token_a].background_delivery == "history"

    controller._on_transcription_ready("transcript A", request_token=token_a)

    assert [e.text for e in history.load()] == ["transcript A"]
    assert inserter.calls == []  # history only, never inserted
    controller.shutdown()
    _ = app


def test_background_insert_failure_does_not_overwrite_clipboard(
    monkeypatch,
    tmp_path,
):
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    class FakeClipboard:
        def __init__(self):
            self.value = "user clipboard"

        def setText(self, text):
            self.value = text

        def text(self):
            return self.value

    clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)

    def insert_text_with_options(
        text,
        target_hwnd=None,
        paste_mode="auto",
        restore_clipboard=True,
        **_kwargs,
    ):
        inserter.calls.append((text, target_hwnd, paste_mode))
        if "transcript A" in text:
            raise TextInsertionError("failed insert")
        return True

    inserter.insert_text_with_options = insert_text_with_options

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token

    controller._on_transcription_ready("transcript B", request_token=token_b)

    # The foreground result joins the deferred one, so the failing paste is
    # the joined text -- and the failure still leaves the clipboard alone.
    assert inserter.calls == [("transcript A transcript B", 321, "auto")]
    assert {e.text for e in history.load()} == {"transcript A", "transcript B"}
    assert clipboard.text() == "user clipboard"
    controller.shutdown()
    _ = app


def test_all_removed_foreground_releases_the_earlier_paste(monkeypatch, tmp_path):
    controller, _app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    try:
        first = _record_and_stop(controller)
        controller.start_recording()
        controller._on_transcription_ready("first result", request_token=first)
        controller.stop_recording()
        second = controller._active_request_token
        assert not inserter.calls
        controller._jobs[second].corrections_removed_all = True
        controller._on_transcription_ready("", request_token=second)
        assert inserter.calls == [("first result", 321, "auto")]
        assert not controller._deferred_background_results
        assert [entry.text for entry in history.load()] == ["first result"]
    finally:
        controller.shutdown()


def test_all_removed_background_finishes_only_its_temporary_copy(monkeypatch, tmp_path):
    controller, _app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    try:
        first = _record_and_stop(controller)
        first_id = controller._jobs[first].source_recording_id
        second = _record_and_stop(controller)
        copy = controller._secured_recordings[first_id]
        assert copy.is_file()
        controller._jobs[first].corrections_removed_all = True
        controller._on_transcription_ready("", request_token=first)
        assert not copy.exists()
        assert first_id not in controller._secured_recordings
        assert controller._last_recording_store.load().recording_id == (
            controller._jobs[second].source_recording_id
        )
        assert not inserter.calls and not history.load()
    finally:
        controller.shutdown()


def test_deferred_background_insert_flushes_when_current_job_fails(
    monkeypatch,
    tmp_path,
):
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token

    assert inserter.calls == []

    controller._on_transcription_failed("provider failed", request_token=token_b)

    assert [e.text for e in history.load()] == ["transcript A"]
    assert inserter.calls == [("transcript A", 321, "auto")]
    assert controller._deferred_background_results == []
    controller.shutdown()
    _ = app


def test_cancel_mode_aborts_old_job_but_keeps_completed_in_history(
    monkeypatch, tmp_path
):
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="cancel"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()  # cancel mode: ask A to stop

    job = controller._jobs[token_a]
    assert job.aborting is True
    assert job.background_delivery == "history"
    # The aborting job is hidden from the queue overlay.
    assert overlay.queue_updates[-1] == []

    # If it still finishes, it is kept in history (never discarded).
    controller._on_transcription_ready("transcript A", request_token=token_a)
    assert [e.text for e in history.load()] == ["transcript A"]
    assert inserter.calls == []
    controller.shutdown()
    _ = app


def test_background_progress_does_not_override_new_recording_overlay(
    monkeypatch,
    tmp_path,
):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    prior_state_count = len(overlay.states)

    controller._on_transcription_progress_result(token_a, "old job still working")

    assert len(overlay.states) == prior_state_count
    assert overlay.states[-1][0] == "Listening"
    controller.shutdown()
    _ = app


def test_cancel_queued_transcription_keeps_completed_result_in_history(
    monkeypatch, tmp_path
):
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.cancel_queued_transcription(token_a)

    job = controller._jobs.get(token_a)
    assert job is not None and job.aborting is True
    assert overlay.queue_updates[-1] == []
    # Foreground cancel reflects in the main overlay area.
    assert overlay.states[-1] == ("Done", "Transcription canceled.")

    # A transcript that still finishes is kept in history, not inserted.
    controller._on_transcription_ready("late A", request_token=token_a)
    assert [e.text for e in history.load()] == ["late A"]
    assert inserter.calls == []
    controller.shutdown()
    _ = app


def test_canceled_job_progress_does_not_restore_processing_overlay(
    monkeypatch,
    tmp_path,
):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.cancel_queued_transcription(token_a)
    prior_state_count = len(overlay.states)

    controller._on_transcription_progress_result(token_a, "canceling old job")

    assert len(overlay.states) == prior_state_count
    assert overlay.states[-1] == ("Done", "Transcription canceled.")
    controller.shutdown()
    _ = app


def test_transcription_canceled_signal_removes_job(monkeypatch, tmp_path):
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.cancel_queued_transcription(token_a)

    # Worker confirms it actually stopped before producing a transcript.
    controller._on_transcription_canceled_result(token_a)

    assert token_a not in controller._jobs
    assert controller._active_request_token is None
    assert history.load() == []
    controller.shutdown()
    _ = app


def test_clear_transcription_queue_aborts_all(monkeypatch, tmp_path):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    token_b = _record_and_stop(controller)
    assert set(controller._jobs) == {token_a, token_b}

    controller.clear_transcription_queue()

    assert all(job.aborting for job in controller._jobs.values())
    assert overlay.queue_updates[-1] == []
    controller.shutdown()
    _ = app


def test_clear_queue_does_not_paste_the_rows_it_is_clearing(
    monkeypatch,
    tmp_path,
):
    """The button says clear, so nothing may be typed into the document.

    Clear queue cancelled the jobs one at a time, and a single row's cancel
    deliberately flushes the deferred inserts beside it -- otherwise the ✕ on
    one row would strand the finished transcripts on the others. On the first
    iteration those others were still pending, so clearing a queue that held
    two finished transcripts and one running job pasted both of them. Which
    ones survived depended purely on the order the loop reached them in: a row
    cancelled before the flush was discarded, one cancelled after it was
    typed. Stopping every job first makes the flush find nothing.
    """
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller._on_transcription_ready("transcript A.", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token
    controller.start_recording()
    controller._on_transcription_ready("transcript B.", request_token=token_b)
    controller.stop_recording()

    # Two finished-but-not-inserted rows plus the running one.
    assert len(controller._deferred_background_results) == 2
    assert len(controller._jobs) == 3
    assert inserter.calls == []

    controller.clear_transcription_queue()

    assert inserter.calls == [], (
        f"Clear queue pasted the cleared transcripts: {inserter.calls}"
    )
    assert controller._deferred_background_results == []
    # Nothing is destroyed: both transcripts were saved to history when they
    # finished, which is what the queue rows were waiting on top of.
    assert [e.text for e in history.load()] == ["transcript A.", "transcript B."]
    controller.shutdown()
    _ = app


def test_cancelling_one_row_still_delivers_the_others(monkeypatch, tmp_path):
    """The per-row ✕ keeps its own behaviour, which is the opposite one.

    Cancelling one row must not strand the finished transcripts beside it, so
    that path still flushes. Only Clear queue changed.
    """
    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller._on_transcription_ready("transcript A.", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token

    controller.cancel_queued_transcription(token_b)

    assert inserter.calls == [("transcript A.", 321, "auto")]
    controller.shutdown()
    _ = app


def test_cancel_recording_flushes_deferred_background_insert(
    monkeypatch,
    tmp_path,
):
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    # A new recording supersedes A and blocks A's insert while it is active.
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)
    assert controller._deferred_background_results
    assert inserter.calls == []

    # Canceling the blocking recording must deliver the deferred insert instead
    # of leaving it pending until some later recording.
    controller.cancel_current_action()

    assert controller._audio_capture is None
    assert controller._deferred_background_results == []
    assert token_a not in controller._jobs
    assert inserter.calls == [("transcript A", 321, "auto")]
    assert [e.text for e in history.load()] == ["transcript A"]
    controller.shutdown()
    _ = app


def test_cancel_recording_delivers_deferred_insert_despite_active_transcription(
    monkeypatch,
    tmp_path,
):
    """Cancel (Ctrl+Alt+F12) delivers completed pending inserts immediately.

    Regression: with a finished transcript deferred as "Insert Pending" and an
    unrelated newer transcription still running, canceling the active recording
    left the completed one stuck behind the running transcription (blocked by
    ``_active_request_token``) until it finished — up to a minute later, which
    reads as "deleted, only in history". An explicit cancel now delivers the
    completed result right away (into its own captured window); an active
    recording/capture still blocks insertion, and the running transcription
    delivers itself later with no duplicate.
    """
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token1 = _record_and_stop(controller)
    # A second recording supersedes msg1; msg2 becomes the active transcription.
    controller.start_recording()
    controller.stop_recording()
    token2 = controller._active_request_token
    # msg1 finishes while msg2 is still transcribing -> deferred (Insert Pending).
    controller._on_transcription_ready("msg1", request_token=token1)
    assert controller._deferred_background_results
    assert controller._active_request_token == token2
    assert inserter.calls == []

    # A third recording is active while msg2 still transcribes.
    controller.start_recording()
    assert controller._audio_capture is not None

    # Cancel the active recording via the cancel hotkey. The completed msg1 must
    # be delivered now, not left pending behind the still-running msg2.
    controller.cancel_current_action()

    assert controller._audio_capture is None
    assert controller._deferred_background_results == []
    assert inserter.calls == [("msg1", 321, "auto")]

    # msg2 finishing later still delivers itself, with no duplicate msg1.
    controller._on_transcription_ready("msg2", request_token=token2)
    assert inserter.calls == [("msg1", 321, "auto"), ("msg2", 321, "auto")]
    assert [e.text for e in history.load()] == ["msg1", "msg2"]
    controller.shutdown()
    _ = app


def test_cancel_newest_queued_flushes_earlier_deferred_insert(
    monkeypatch,
    tmp_path,
):
    """Canceling the newest (foreground) job still delivers earlier ones.

    Regression: a completed transcript deferred behind the live session was
    left stuck when the blocking foreground job was canceled from the overlay
    queue row, so nothing was inserted at all — not even the earlier recording
    that had already finished and should have been pasted.
    """
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    # A second recording supersedes A and defers A's insert behind the live
    # session; A finishes while B is still being recorded.
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token

    assert controller._deferred_background_results
    assert controller._jobs[token_a].insertion_deferred is True
    assert inserter.calls == []

    # Cancel the newest (foreground) transcription B from the overlay queue.
    # The earlier finished transcript A must still be delivered.
    controller.cancel_queued_transcription(token_b)

    # B is aborting (kept for its winding-down worker); A was flushed + inserted.
    assert controller._jobs[token_b].aborting is True
    assert token_a not in controller._jobs
    assert controller._deferred_background_results == []
    assert inserter.calls == [("transcript A", 321, "auto")]
    assert [e.text for e in history.load()] == ["transcript A"]
    assert overlay.states[-1] == ("Done", "Transcription canceled.")
    controller.shutdown()
    _ = app


def test_immediate_background_insert_delivers_while_transcribing(
    monkeypatch,
    tmp_path,
):
    """With immediate_background_insert on, a finished queued result inserts
    right away even while another transcription is still running."""
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(
        controller._settings, immediate_background_insert=True
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller.stop_recording()
    token_b = controller._active_request_token
    # A finishes while B is still transcribing: inserted immediately, not
    # deferred behind B.
    controller._on_transcription_ready("msg A", request_token=token_a)
    assert inserter.calls == [("msg A", 321, "auto")]
    assert controller._deferred_background_results == []

    controller._on_transcription_ready("msg B", request_token=token_b)
    assert inserter.calls[-1] == ("msg B", 321, "auto")
    assert [e.text for e in history.load()] == ["msg A", "msg B"]
    controller.shutdown()
    _ = app


def test_immediate_insert_during_batch_recording(monkeypatch, tmp_path):
    """A finished result pastes the moment it is ready, even while a new batch
    recording is running: focus is restored to the finished job's window (the
    original queue behavior; the held-modifier Ctrl+V fix made it safe)."""
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(
        controller._settings, immediate_background_insert=True
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    assert controller._audio_capture is not None
    focus.current = 555  # even after switching windows mid-recording

    controller._on_transcription_ready("msg A", request_token=token_a)

    assert inserter.calls == [("msg A", 321, "auto")]
    assert controller._deferred_background_results == []
    assert focus.restore_calls == [987]
    controller.shutdown()
    _ = app


def test_immediate_insert_blocked_during_streaming_recording(
    monkeypatch,
    tmp_path,
):
    """A streaming recording allows no mid-recording background paste into
    another window. (One for its own window goes ahead of the stream's first
    live insert, for the order: `test_controller_edit_and_order.py`.)"""
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(
        controller._settings, immediate_background_insert=True
    )

    focus.captured = 111
    token_a = _record_and_stop(controller)
    focus.captured = 987
    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    assert controller._streaming_recording is True

    controller._on_transcription_ready("msg A", request_token=token_a)

    assert inserter.calls == []
    assert controller._deferred_background_results
    controller.shutdown()
    _ = app


def test_streaming_abort_preserves_partial_transcript(monkeypatch, tmp_path):
    """An aborted stream keeps its partial transcript in history and overlay.

    Regression: a focus-change or cancel abort dropped everything already
    transcribed from the UI and history; only the text pasted so far survived
    in the target window.
    """
    controller, app, overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    assert controller._streaming_recording is True

    controller._on_transcription_partial("hello world this is a partial")
    controller._abort_streaming_session(
        "Streaming aborted: target window focus changed.",
        beep=False,
        finalize_stream=False,
    )

    assert [e.text for e in history.load()] == ["hello world this is a partial"]
    assert overlay.states[-1][0] == "Error"
    assert "Partial transcript" in overlay.states[-1][1]
    assert controller._last_transcript == "hello world this is a partial"
    controller.shutdown()
    _ = app


def test_silence_gate_skips_transcription_of_silent_recording(
    monkeypatch,
    tmp_path,
):
    import io
    import wave

    import numpy as np

    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, silence_gate_enabled=True)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        # Room tone at about -60 dBFS: a live microphone the gate refuses.
        # Exact zeros are the microphone's fault and get their own text.
        wav_file.writeframes(
            (np.random.default_rng(0).standard_normal(16000) * 33)
            .astype(np.int16)
            .tobytes()
        )
    silence = buffer.getvalue()
    monkeypatch.setattr(FakeCapture, "stop", lambda _self, **_kwargs: silence)

    controller.start_recording()
    controller.stop_recording()

    # A real, decodable but silent recording is what the gate is for.
    assert controller._active_request_token is None
    assert controller._executor.calls == []
    assert overlay.states[-1][0] == "Done"
    assert "No speech detected" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_silence_gate_passes_recording_with_speech(monkeypatch, tmp_path):
    import io
    import wave

    import numpy as np

    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, silence_gate_enabled=True)

    audio = np.zeros(16000, dtype=np.float32)
    audio[:1600] = 0.05  # whisper-level burst above the default threshold
    pcm = (audio * 32767.0).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(pcm.tobytes())

    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = buffer.getvalue()
    controller.stop_recording()

    assert controller._active_request_token is not None
    assert len(controller._executor.calls) == 1
    controller.shutdown()
    _ = app


# --- The Silero speech check behind the level gate -------------------------
#
# The level gate skips a recording whose loudest 100 ms stays below the
# threshold; everything louder used to be transcribed, typing and a fan
# included, and a speech model hallucinates words from those. The speech
# check skips a recording the level gate admits only when a COMPLETE scan
# finds no window reaching SILERO_BATCH_MIN_PROBABILITY. The non-speech
# signals are SYNTHETIC (tests/speech_fixtures.py); the speech is the six
# LibriSpeech excerpts.


def _gated_controller(
    monkeypatch, tmp_path, *, enabled=True, wait_for_speech_model=True
):
    # The gate is in the settings the controller starts with, so its start
    # loads the speech model in the background as the app's does.
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", silence_gate_enabled=enabled
    )
    # A stop before the load finished would leave the recording unmeasured,
    # which is not what these tests are about.
    if wait_for_speech_model:
        _join_speech_model_loader()
    return controller, app, overlay


def _stop_with(controller, wav):
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = wav
    controller.stop_recording()


def _peak_level_lines(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("recording_peak_level")
    ]


_NON_SPEECH_THE_LEVEL_GATE_ADMITS = {
    "typing-120wpm": lambda: typing(120, 3.0),
    "room-tone-42dBFS": lambda: room_tone(3.0, rms=0.008),
    "thump-after-a-pause": lambda: after_a_pause(low_thump()),
}


@pytest.mark.parametrize("name", sorted(_NON_SPEECH_THE_LEVEL_GATE_ADMITS))
def test_the_speech_check_skips_a_recording_the_level_gate_admits(
    monkeypatch, tmp_path, caplog, real_silero, name
):
    samples = _NON_SPEECH_THE_LEVEL_GATE_ADMITS[name]()
    wav = wav_bytes(samples)
    assert measure_peak_windowed_rms(wav) >= DEFAULT_SILENCE_GATE_THRESHOLD
    controller, app, overlay = _gated_controller(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO)

    _stop_with(controller, wav)

    assert controller._executor.calls == []
    assert controller._active_request_token is None
    state, detail = overlay.states[-1]
    assert state == "Done"
    assert detail.startswith("No speech detected")
    assert "speech check" in detail
    assert "Settings -> Audio" in detail
    skip_lines = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("silence_gate_skipped")
    ]
    assert len(skip_lines) == 1
    assert "reason=speech_check" in skip_lines[0]
    assert "level=" in skip_lines[0]
    assert "silero_max_probability=" in skip_lines[0]
    # A skip needs both scans, so the amplified one ran and is logged.
    peak_lines = _peak_level_lines(caplog)
    assert len(peak_lines) == 1
    assert re.search(r"silero_amplified_max_probability=0\.\d{3}", peak_lines[0])
    controller.shutdown()
    _ = app


def _speech_recordings():
    cases = []
    for name, samples in sorted(speech_excerpts().items()):
        cases.append((f"{name}-alone", samples))
        cases.append((f"{name}-after-a-pause", after_a_pause(samples)))
        quiet = (samples.astype(np.float32) * 10 ** (-20 / 20)).astype(np.int16)
        cases.append((f"{name}-at-20dB-after-a-pause", after_a_pause(quiet)))
    return cases


@pytest.mark.parametrize(
    "samples",
    [case[1] for case in _speech_recordings()],
    ids=[case[0] for case in _speech_recordings()],
)
def test_the_speech_check_never_skips_a_recorded_word(
    monkeypatch, tmp_path, real_silero, samples
):
    wav = wav_bytes(samples)
    if measure_peak_windowed_rms(wav) < DEFAULT_SILENCE_GATE_THRESHOLD:
        pytest.skip("the level gate refuses this recording before the speech check")
    controller, app, _overlay = _gated_controller(monkeypatch, tmp_path)

    _stop_with(controller, wav)

    assert len(controller._executor.calls) == 1
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("name", sorted(speech_excerpts()))
def test_quiet_speech_lifted_over_the_level_gate_by_a_keystroke_is_not_skipped(
    monkeypatch, tmp_path, real_silero, name
):
    # A word whose loudest 100 ms is the quietest level the Audio tab lets the
    # silence gate admit, followed by the stop key's clack: the clack lifts
    # the recording over the default level gate, and Silero, which scores by
    # level, gave five of the six words 0.06-0.14 at their own level -- below
    # the cut. faster-whisper medium still transcribes speech that quiet, so
    # skipping it would drop a real dictation. The scan of the copy amplified
    # by SILERO_BATCH_QUIET_SPEECH_GAIN scores every one of them 0.80 or more.
    word = at_peak_level(speech_excerpts()[name], SILENCE_GATE_THRESHOLD_MIN)
    silence = np.zeros(1600, dtype=np.int16)
    wav = wav_bytes(concat(word, silence, key_clack(), silence[:800]))
    assert measure_peak_windowed_rms(wav) >= DEFAULT_SILENCE_GATE_THRESHOLD
    controller, app, _overlay = _gated_controller(monkeypatch, tmp_path)

    _stop_with(controller, wav)

    assert len(controller._executor.calls) == 1
    controller.shutdown()
    _ = app


def test_every_batch_stop_logs_the_speech_measurement(
    monkeypatch, tmp_path, caplog, real_silero
):
    controller, app, _overlay = _gated_controller(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO)

    _stop_with(controller, wav_bytes(after_a_pause(speech_excerpts()["word_220ms"])))

    lines = _peak_level_lines(caplog)
    assert len(lines) == 1
    assert "silero_speech_seconds=" in lines[0]
    assert "silero_max_probability=" in lines[0]
    assert "silero_speech_seconds=unavailable" not in lines[0]
    # Speech settles the answer on the first scan; the second never runs.
    assert "silero_amplified_max_probability=not_run" in lines[0]
    assert len(controller._executor.calls) == 1
    controller.shutdown()
    _ = app


def test_an_unavailable_speech_check_never_skips(
    monkeypatch, tmp_path, caplog, real_silero
):
    # The graph cannot be loaded -- the faster_whisper asset is missing.
    from stt_app import silero_vad

    silero_vad.reset_silero_for_tests()
    monkeypatch.setattr(silero_vad, "silero_asset_path", lambda: None)
    controller, app, _overlay = _gated_controller(monkeypatch, tmp_path)
    assert silero_vad.load_failed_recently()
    caplog.set_level(logging.INFO)

    _stop_with(controller, wav_bytes(typing(120, 3.0)))

    assert len(controller._executor.calls) == 1
    lines = _peak_level_lines(caplog)
    assert len(lines) == 1
    assert "silero_speech_seconds=unavailable" in lines[0]
    controller.shutdown()
    _ = app


def test_a_speech_check_that_raises_never_skips(monkeypatch, tmp_path, real_silero):
    from stt_app import silero_vad

    def broken(*_args, **_kwargs):
        raise RuntimeError("scan exploded")

    monkeypatch.setattr(silero_vad, "check_speech_wav", broken)
    controller, app, _overlay = _gated_controller(monkeypatch, tmp_path)

    _stop_with(controller, wav_bytes(typing(120, 3.0)))

    assert len(controller._executor.calls) == 1
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("enabled", "make"),
    [
        (False, lambda: typing(120, 3.0)),
        (True, lambda: room_tone(3.0)),
    ],
    ids=["gate-off", "below-the-level-gate"],
)
def test_the_speech_check_runs_only_when_its_answer_can_skip(
    monkeypatch, tmp_path, caplog, real_silero, enabled, make
):
    # The check costs a scan on the Qt thread at every stop. With the gate off
    # nothing can be skipped, and below the level threshold the level gate has
    # already skipped the recording: in both its answer would decide nothing.
    from stt_app import silero_vad

    calls = []
    real_check = silero_vad.check_speech_wav

    def counting_check(*args, **kwargs):
        calls.append(1)
        return real_check(*args, **kwargs)

    monkeypatch.setattr(silero_vad, "check_speech_wav", counting_check)
    controller, app, _overlay = _gated_controller(
        monkeypatch, tmp_path, enabled=enabled
    )
    caplog.set_level(logging.INFO)

    _stop_with(controller, wav_bytes(make()))

    assert calls == []
    # Gate off: transcribed as before. Below the level gate: skipped by it.
    assert len(controller._executor.calls) == (0 if enabled else 1)
    lines = _peak_level_lines(caplog)
    assert len(lines) == 1
    assert "silero_speech_seconds=not_run" in lines[0]
    controller.shutdown()
    _ = app


def _join_speech_model_loader():
    from stt_app import silero_vad

    loader = getattr(silero_vad, "_loader_thread", None)
    if loader is not None:
        loader.join(timeout=10)
        assert not loader.is_alive(), "the speech model loader did not finish"


def test_the_first_stop_does_not_build_the_speech_model_on_its_thread(
    monkeypatch, tmp_path, caplog, real_silero
):
    # Building the session imports ONNX Runtime and loads the graph: 123-275 ms
    # cold. A stop arriving before the background load has finished must not
    # do that work on the Qt thread; it leaves the recording unmeasured, which
    # never skips it.
    from stt_app import silero_vad

    silero_vad.reset_silero_for_tests()
    caller = threading.get_ident()
    release = threading.Event()
    builders = []
    real_build = silero_vad._build_session

    def recording_build():
        builders.append(threading.get_ident())
        if threading.get_ident() != caller:
            release.wait(timeout=10)
        return real_build()

    monkeypatch.setattr(silero_vad, "_build_session", recording_build)
    controller, app, overlay = _gated_controller(
        monkeypatch, tmp_path, wait_for_speech_model=False
    )
    caplog.set_level(logging.INFO)
    try:
        started = time.monotonic()
        _stop_with(controller, wav_bytes(typing(120, 3.0)))
        elapsed = time.monotonic() - started

        assert caller not in builders
        assert len(controller._executor.calls) == 1
        # The build is held for up to 10 s; a stop that waited for it -- on
        # the loader's lock, say -- would take that long.
        assert elapsed < 2.0, f"the stop waited {elapsed:.2f} s for the build"
        lines = _peak_level_lines(caplog)
        assert len(lines) == 1
        assert "silero_speech_seconds=loading" in lines[0]
    finally:
        release.set()
        _join_speech_model_loader()
        controller.shutdown()
    _ = app, overlay


def test_the_speech_model_loads_in_the_background_when_the_controller_starts(
    monkeypatch, tmp_path, real_silero
):
    from stt_app import silero_vad

    silero_vad.reset_silero_for_tests()
    caller = threading.get_ident()
    builders = []
    real_build = silero_vad._build_session

    def recording_build():
        builders.append(threading.get_ident())
        return real_build()

    monkeypatch.setattr(silero_vad, "_build_session", recording_build)
    controller, app, _overlay = _gated_controller(
        monkeypatch, tmp_path, wait_for_speech_model=False
    )
    try:
        _join_speech_model_loader()
        assert builders, "the controller never started loading the speech model"
        assert caller not in builders

        _stop_with(controller, wav_bytes(typing(120, 3.0)))

        # Loaded before the stop, so the stop measured and skipped the typing.
        assert controller._executor.calls == []
    finally:
        controller.shutdown()
    _ = app


def test_switching_the_silence_gate_on_loads_the_speech_model(
    monkeypatch, tmp_path, real_silero
):
    # With the gate off at start nothing is loaded; a settings save that
    # switches it on must start the background load, or the first gated stop
    # after it would go unmeasured.
    from stt_app import silero_vad

    silero_vad.reset_silero_for_tests()
    controller, app, _overlay = _gated_controller(
        monkeypatch, tmp_path, enabled=False, wait_for_speech_model=False
    )
    try:
        _join_speech_model_loader()
        assert silero_vad.loaded_session() is None

        controller._settings_store._settings = replace(
            controller.settings, silence_gate_enabled=True
        )
        controller.reload_settings(re_register_hotkey=False)
        _join_speech_model_loader()

        assert silero_vad.loaded_session() is not None
    finally:
        controller.shutdown()
    _ = app


def test_a_scan_cut_short_by_its_budget_never_skips(monkeypatch, tmp_path, real_silero):
    # Past the budget the rest of the recording was never looked at, so a
    # low score so far proves nothing about it.
    monkeypatch.setattr("stt_app.controller.SILERO_BATCH_MAX_SCAN_S", 1.0)
    controller, app, _overlay = _gated_controller(monkeypatch, tmp_path)

    _stop_with(controller, wav_bytes(typing(120, 3.0)))

    assert len(controller._executor.calls) == 1
    controller.shutdown()
    _ = app


def test_a_speech_check_skip_marks_the_recording_its_persist_wrote(
    monkeypatch, tmp_path, real_silero
):
    controller, app, overlay = _gated_controller(monkeypatch, tmp_path)
    store = FakeLastRecordingStore()
    controller._last_recording_store = store

    _stop_with(controller, wav_bytes(typing(120, 3.0)))

    assert controller._executor.calls == []
    assert store.skipped_ids == [controller._last_persisted_recording_id]
    assert controller._last_persisted_recording_id
    assert store.canceled_ids == []
    assert "speech check" in overlay.states[-1][1]
    assert "Settings -> Import Audio -> Use last recording" in overlay.states[-1][1]
    controller.shutdown()
    _ = app


def test_insert_target_current_window_pastes_at_focus_at_insert_time(
    monkeypatch,
    tmp_path,
):
    """insert_target=current_window sends the transcript to the control that
    is focused when the result is ready, not the recording-start snapshot."""
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, insert_target="current_window")

    token_a = _record_and_stop(controller)
    # The user moves to another window before the transcript is ready.
    focus.current = 111
    focus.current_focus = 222
    focus.current_caret = 333

    controller._on_transcription_ready("msg A", request_token=token_a)

    assert inserter.calls == [("msg A", 333, "auto")]
    controller.shutdown()
    _ = app


def test_missing_recording_window_preserves_text_until_manual_insert(
    monkeypatch, tmp_path
):
    controller, app, overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    focus.captured = focus.captured_focus = focus.captured_caret = None
    focus.current = focus.current_focus = focus.current_caret = None
    token = _record_and_stop(controller)
    focus.current, focus.current_focus, focus.current_caret = 111, 222, 333

    controller._on_transcription_ready("kept transcript", request_token=token)

    assert inserter.calls == []
    assert [entry.text for entry in history.load()] == ["kept transcript"]
    assert overlay.states[-1][0] == "Error"
    assert "No window was captured" in overlay.states[-1][1]
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

    # The user moves into the desired field and presses Insert.
    controller.insert_failed_text()

    assert inserter.calls == [("kept transcript", 333, "auto")]
    assert overlay.queue_kinds[-1] == []
    controller.shutdown()
    _ = app


def test_current_window_mode_pastes_when_no_recording_window_was_captured(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", insert_target="current_window"
    )
    focus.captured = focus.captured_focus = focus.captured_caret = None
    focus.current = focus.current_focus = focus.current_caret = None
    token = _record_and_stop(controller)
    focus.current, focus.current_focus, focus.current_caret = 111, 222, 333

    controller._on_transcription_ready("current window", request_token=token)

    assert inserter.calls == [("current window", 333, "auto")]
    controller.shutdown()
    _ = app


def test_stream_without_a_recording_window_keeps_live_text_for_finalize(
    monkeypatch, tmp_path
):
    controller, app, overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, mode="streaming")
    focus.captured = focus.captured_focus = focus.captured_caret = None
    focus.current = focus.current_focus = focus.current_caret = None
    controller.start_recording()
    focus.current, focus.current_focus, focus.current_caret = 111, 222, 333

    for partial in ("one two", "one two three", "one two three four"):
        controller._on_transcription_partial(partial)

    assert inserter.calls == []
    assert controller._stream_insert_failures == 0
    assert overlay.states[-1] == ("Listening", "Live: one two three four")
    controller.stop_recording()
    controller._on_transcription_ready(
        "one two three four", request_token=controller._active_request_token
    )

    assert inserter.calls == []
    assert [entry.text for entry in history.load()] == ["one two three four"]
    assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    controller.shutdown()
    _ = app


def test_retry_without_a_recording_window_captures_the_window_when_chosen(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._last_failed_wav_bytes = b"retry this recording"
    assert controller.retry_last_transcription()
    focus.current, focus.current_focus, focus.current_caret = 111, 222, 333

    controller._on_transcription_ready(
        "retry result", request_token=controller._active_request_token
    )

    assert focus.restore_calls == [987]
    assert inserter.calls == [("retry result", 321, "auto")]
    controller.shutdown()
    _ = app


def test_retry_captures_its_own_window_beside_a_newer_batch_job(monkeypatch, tmp_path):
    controller, _app, _overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    try:
        failed = _record_and_stop(controller)
        controller._on_transcription_failed("temporary failure", request_token=failed)

        focus.captured = focus.current = 111
        focus.captured_focus = focus.current_focus = 222
        focus.captured_caret = focus.current_caret = 333
        unrelated = _record_and_stop(controller)

        # Request Retry from the original editor while the new job owns the
        # controller's shared recording target for a different window.
        focus.current, focus.current_focus, focus.current_caret = 987, 654, 321
        assert controller.retry_last_transcription()
        retry = controller._active_request_token
        controller._on_transcription_ready("newer result", request_token=unrelated)
        controller._on_transcription_ready("retry result", request_token=retry)

        assert inserter.calls == [
            ("newer result", 333, "auto"),
            ("retry result", 321, "auto"),
        ]
        assert [entry.text for entry in history.load()] == [
            "newer result",
            "retry result",
        ]
    finally:
        controller.shutdown()


@pytest.mark.parametrize("paste_mode", ["wm_paste", "auto"])
def test_paste_uses_the_caret_of_the_restored_window(monkeypatch, tmp_path, paste_mode):
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", paste_mode=paste_mode
    )
    token = _record_and_stop(controller)
    focus.current, focus.current_focus, focus.current_caret = 111, 222, 333

    def restore_window(hwnd):
        assert hwnd == 987
        focus.current, focus.current_focus, focus.current_caret = hwnd, 444, 555
        return True

    monkeypatch.setattr(focus, "restore_target_window", restore_window)

    controller._on_transcription_ready("new field", request_token=token)

    assert inserter.calls == [("new field", 555, paste_mode)]
    controller.shutdown()
    _ = app


def test_deferred_inserts_coalesce_into_one_paste_per_target(
    monkeypatch,
    tmp_path,
):
    """Queued results for the same window flush as a single paste.

    Each separate paste is its own clipboard set/paste/restore cycle and thus
    its own race window against the target app; flushing six queued results as
    six pastes meant six chances to lose one. Same-target results are joined
    (space-separated) and inserted in one cycle instead -- and the foreground
    result that triggered the flush joins them too. It used to follow as a
    second paste within the same call, overwriting the clipboard while the
    target may not have read the first one yet.
    """
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    beeps: list[None] = []
    monkeypatch.setattr(controller, "_play_completion_beep", lambda: beeps.append(None))

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller._on_transcription_ready("transcript A.", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token
    controller.start_recording()
    controller._on_transcription_ready("transcript B.", request_token=token_b)
    controller.stop_recording()
    token_c = controller._active_request_token

    assert len(controller._deferred_background_results) == 2
    assert inserter.calls == []

    controller._on_transcription_ready("transcript C.", request_token=token_c)

    assert inserter.calls == [
        ("transcript A. transcript B. transcript C.", 321, "auto"),
    ]
    # The overlay still shows the foreground result, and Copy/Edit act on it.
    assert overlay.states[-1] == ("Done", "transcript C.")
    assert controller._last_transcript == "transcript C."
    assert controller._last_history_entry is not None
    assert controller._last_history_entry.text == "transcript C."
    # One paste, one completion tone.
    assert len(beeps) == 1
    assert [e.text for e in history.load()] == [
        "transcript A.",
        "transcript B.",
        "transcript C.",
    ]
    assert controller._deferred_background_results == []
    assert controller._jobs == {}
    controller.shutdown()
    _ = app


def test_deferred_inserts_flush_per_target_window(monkeypatch, tmp_path):
    """Queued results for different windows stay separate pastes."""
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    focus.captured = 111
    focus.captured_focus = 222
    focus.captured_caret = 333
    controller.start_recording()
    controller._on_transcription_ready("msg A", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token
    focus.captured = 444
    focus.captured_focus = 555
    focus.captured_caret = 666
    controller.start_recording()
    controller._on_transcription_ready("msg B", request_token=token_b)
    controller.stop_recording()
    token_c = controller._active_request_token

    controller._on_transcription_ready("msg C", request_token=token_c)

    assert inserter.calls == [
        ("msg A", 321, "auto"),
        ("msg B", 333, "auto"),
        ("msg C", 666, "auto"),
    ]
    controller.shutdown()
    _ = app


class SelectiveTextInserter(PacedTextInserter):
    """Fails the pastes whose text contains one of the configured words.

    `fail` raises the ordinary `TextInsertionError` (nothing reached the
    target); `maybe` raises `TextMayHaveBeenPastedError` (the keystroke went
    out and only the cleanup failed).
    """

    def __init__(self):
        super().__init__()
        self.fail: set[str] = set()
        self.maybe: set[str] = set()

    def insert_text_with_options(
        self,
        text,
        target_hwnd=None,
        paste_mode="auto",
        restore_clipboard=True,
        **_kwargs,
    ):
        if any(word in text for word in self.maybe):
            self.calls.append((text, target_hwnd, paste_mode))
            self.paste_times.append(self.now)
            self.last_keystroke_at = self.now
            raise TextMayHaveBeenPastedError("clipboard restore failed")
        if any(word in text for word in self.fail):
            self.calls.append((text, target_hwnd, paste_mode))
            raise TextInsertionError("Target window focus could not be restored.")
        return super().insert_text_with_options(
            text,
            target_hwnd=target_hwnd,
            paste_mode=paste_mode,
            restore_clipboard=restore_clipboard,
        )


def _fake_clipboard(monkeypatch):
    """Keep a failing insert's clipboard fallback off the real clipboard."""

    class FakeClipboard:
        def __init__(self):
            self.texts = []

        def setText(self, text):
            self.texts.append(text)

    clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)
    return clipboard


def _record_several(controller, count):
    return [_record_and_stop(controller) for _ in range(count)]


def _queue_labels(overlay):
    return [label for _token, label in overlay.queue_updates[-1]]


# -- Paste pacing ------------------------------------------------------------


def test_a_background_result_inside_the_restore_window_waits_and_coalesces(
    monkeypatch, tmp_path, caplog
):
    """Two results 300 ms apart after a paste go out as one paste, later.

    A SendInput paste returns at the keystroke and the clipboard is restored
    `CLIPBOARD_RESTORE_DELAY_S` afterwards, because a target may read the
    clipboard that late. A second paste inside that window overwrote the
    clipboard the first target had not read yet. Results arriving inside
    the window wait for its end and are joined into one paste.
    """
    caplog.set_level(logging.INFO, logger="test.controller.queue")
    controller, app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=PacedTextInserter(),
        immediate_background_insert=True,
    )
    try:
        token_a, token_b, token_c, token_d = _record_several(controller, 4)
        assert controller._active_request_token == token_d

        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        assert inserter.calls == [("transcript A.", 321, "auto")]

        inserter.now = 1000.2
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        assert len(inserter.calls) == 1, inserter.calls
        assert controller._paste_pace_timer.isActive()
        assert controller._paste_pace_timer.interval() == 1300

        inserter.now = 1000.5
        controller._on_transcription_ready("transcript C.", request_token=token_c)
        assert len(inserter.calls) == 1, inserter.calls
        assert controller._paste_pace_timer.interval() == 1000
        assert [job.token for job, _ in controller._deferred_background_results] == [
            token_b,
            token_c,
        ]
        assert "paste_paced wait_ms=1300 joined=1" in caplog.text
        assert "paste_paced wait_ms=1000 joined=2" in caplog.text

        inserter.now = 1001.5
        controller._on_paste_pace_timeout()

        assert inserter.calls[1:] == [("transcript B. transcript C.", 321, "auto")]
        assert inserter.paste_times == [1000.0, 1001.5]
        assert controller._deferred_background_results == []
        assert set(controller._jobs) == {token_d}
        assert [e.text for e in history.load()] == [
            "transcript A.",
            "transcript B.",
            "transcript C.",
        ]
    finally:
        controller.shutdown()
    _ = app


def test_a_background_result_outside_the_restore_window_pastes_at_once(
    monkeypatch, tmp_path, caplog
):
    caplog.set_level(logging.INFO, logger="test.controller.queue")
    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=PacedTextInserter(),
        immediate_background_insert=True,
    )
    try:
        token_a, token_b, _token_c = _record_several(controller, 3)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        inserter.now = 1001.5
        controller._on_transcription_ready("transcript B.", request_token=token_b)

        assert inserter.calls == [
            ("transcript A.", 321, "auto"),
            ("transcript B.", 321, "auto"),
        ]
        assert not controller._paste_pace_timer.isActive()
        assert "paste_paced" not in caplog.text
    finally:
        controller.shutdown()
    _ = app


def test_paced_results_for_different_targets_stay_separate_pastes(
    monkeypatch, tmp_path
):
    """The window is global (one clipboard); the coalescing stays per target.

    A late reader of the first paste reads whatever the clipboard holds then,
    whichever window the next paste is aimed at, so a paste into another
    window waits as well; but it is never joined with text for a different
    window, and the two go out one window apart.
    """
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=PacedTextInserter(),
        immediate_background_insert=True,
    )
    try:
        token_a = _record_and_stop(controller)
        focus.captured, focus.captured_focus, focus.captured_caret = 111, 222, 333
        token_b = _record_and_stop(controller)
        focus.captured, focus.captured_focus, focus.captured_caret = 987, 654, 321
        token_c = _record_and_stop(controller)
        _record_and_stop(controller)

        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        inserter.now = 1000.2
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        inserter.now = 1000.4
        controller._on_transcription_ready("transcript C.", request_token=token_c)
        assert len(inserter.calls) == 1
        assert controller._paste_pace_timer.interval() == 1100

        inserter.now = 1001.5
        controller._on_paste_pace_timeout()
        assert inserter.calls[1:] == [("transcript B.", 333, "auto")]
        assert controller._paste_pace_timer.isActive()
        assert controller._paste_pace_timer.interval() == 1500

        inserter.now = 1003.0
        controller._on_paste_pace_timeout()
        assert inserter.calls[2:] == [("transcript C.", 321, "auto")]
        assert inserter.paste_times == [1000.0, 1001.5, 1003.0]
    finally:
        controller.shutdown()
    _ = app


def test_a_paced_foreground_result_shows_at_once_and_pastes_after_the_window(
    monkeypatch, tmp_path
):
    """The overlay, history and Copy/Edit do not wait; only the paste does.

    The paste then goes out at the end of the window even though a newer
    transcription is in flight by then: it was the foreground result, and
    nothing about a newer job changes where it belongs.
    """
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=PacedTextInserter()
    )
    beeps: list[None] = []
    monkeypatch.setattr(controller, "_play_completion_beep", lambda: beeps.append(None))
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        assert inserter.calls == [("transcript A.", 321, "auto")]
        assert beeps == [None]

        token_b = _record_and_stop(controller)
        inserter.now = 1000.4
        controller._on_transcription_ready("transcript B.", request_token=token_b)

        assert len(inserter.calls) == 1
        assert overlay.states[-1] == ("Done", "transcript B.")
        assert controller._last_transcript == "transcript B."
        assert controller._last_history_entry.text == "transcript B."
        assert [e.text for e in history.load()] == ["transcript A.", "transcript B."]
        # Held by the pace alone, so not listed as a queue row.
        assert _queue_labels(overlay) == []
        assert beeps == [None]

        token_c = _record_and_stop(controller)
        assert controller._active_request_token == token_c

        inserter.now = 1001.5
        controller._on_paste_pace_timeout()

        assert inserter.calls[1:] == [("transcript B.", 321, "auto")]
        assert beeps == [None, None]
        assert set(controller._jobs) == {token_c}
        assert overlay.states[-1] == ("Processing", "Transcribing audio...")
    finally:
        controller.shutdown()
    _ = app


def test_a_joined_foreground_paste_that_fails_offers_the_joined_text(
    monkeypatch, tmp_path
):
    """The existing rule for a coalesced queue paste, now for the foreground.

    The failed paste carried both transcripts, so the Error shows, copies and
    offers Insert for both; there is no single history entry, so Edit
    refuses, and the clipboard is left alone as for every queued paste.
    """

    class FakeClipboard:
        value = "user clipboard"

        def setText(self, text):
            self.value = text

        def text(self):
            return self.value

    clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=FakeTextInserter(True)
    )
    messages: list[str] = []
    controller.background_insertion_failed.connect(messages.append)
    try:
        token_a = _record_and_stop(controller)
        controller.start_recording()
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        controller.stop_recording()
        token_b = controller._active_request_token

        controller._on_transcription_ready("transcript B.", request_token=token_b)

        joined = "transcript A. transcript B."
        assert inserter.calls == [(joined, 321, "auto")]
        state, detail = overlay.states[-1]
        assert state == "Error"
        assert detail.endswith(joined)
        kwargs = overlay.state_kwargs[-1]
        assert kwargs["copy_text"] == joined
        assert kwargs["error_action"] == "insert"
        assert controller._last_transcript == joined
        assert controller._insert_action_text == joined
        assert controller._last_history_entry is None
        assert clipboard.text() == "user clipboard"
        assert "2 queued transcriptions" in messages[-1]
    finally:
        controller.shutdown()
    _ = app


def test_shutdown_stops_the_paste_pace_timer(monkeypatch, tmp_path):
    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=PacedTextInserter(),
        immediate_background_insert=True,
    )
    token_a, token_b, _token_c = _record_several(controller, 3)
    inserter.now = 1000.0
    controller._on_transcription_ready("transcript A.", request_token=token_a)
    inserter.now = 1000.2
    controller._on_transcription_ready("transcript B.", request_token=token_b)
    assert controller._paste_pace_timer.isActive()

    controller.shutdown()

    assert not controller._paste_pace_timer.isActive()
    _ = app


# -- Re-paste of the last delivered text -------------------------------------


def test_a_re_paste_after_a_background_success_pastes_that_jobs_text(
    monkeypatch, tmp_path
):
    """ "Insert transcript again" means the text that reached a window last.

    A queued result pasted in the background is the last thing that landed
    in a document, while the overlay keeps showing the foreground result:
    the re-paste pastes the queued one, Copy and Edit keep the shown one.
    Once the next foreground result is on screen it is the last delivered
    text again.
    """
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", immediate_background_insert=True
    )
    try:
        token_x = _record_and_stop(controller)
        controller._on_transcription_ready("transcript X.", request_token=token_x)
        token_a = _record_and_stop(controller)
        token_b = _record_and_stop(controller)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        assert inserter.calls[-1] == ("transcript A.", 321, "auto")
        painted = list(overlay.states)

        controller.repaste_last_transcript()

        assert inserter.calls[-1] == ("transcript A.", 321, "auto")
        assert len(inserter.calls) == 3
        assert overlay.states == painted
        assert controller._last_transcript == "transcript X."
        assert controller._last_history_entry.text == "transcript X."

        controller._on_transcription_ready("transcript B.", request_token=token_b)
        controller.repaste_last_transcript()
        assert inserter.calls[-1] == ("transcript B.", 321, "auto")
        assert overlay.states[-1] == ("Done", "transcript B.")
    finally:
        controller.shutdown()
    _ = app


def test_a_re_paste_after_a_coalesced_background_paste_pastes_the_joined_text(
    monkeypatch, tmp_path
):
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    try:
        token_a = _record_and_stop(controller)
        controller.start_recording()
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        controller.stop_recording()
        token_b = controller._active_request_token
        controller.start_recording()
        controller._on_transcription_ready("transcript B.", request_token=token_b)

        controller.cancel_current_action()

        joined = "transcript A. transcript B."
        assert inserter.calls == [(joined, 321, "auto")]

        controller.repaste_last_transcript()

        assert inserter.calls[-1] == (joined, 321, "auto")
        assert overlay.states[-1] == ("Done", joined)
        assert controller._last_transcript == joined
        assert controller._last_history_entry is None
    finally:
        controller.shutdown()
    _ = app


# -- Transcripts that were not inserted (field report, 2026-10-01) -----------


def _not_inserted_rows(overlay):
    return [
        (token, label)
        for token, label in overlay.queue_updates[-1]
        if "inserted" in label.lower() and "pending insert" not in label.lower()
    ]


def test_every_failed_queued_paste_stays_listed_and_is_not_overwritten(
    monkeypatch, tmp_path
):
    """Six queued results, two of them fail: both stay marked until handled.

    The single Insert offer held one text, a later failure replaced it, and
    with a transcription running it was never painted at all -- the owner
    noticed only later that two transcripts were missing from his prompt.
    Each failed paste now keeps a queue row of its own, and the tray message
    says how many are waiting and how to insert them.
    """
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript B.", "transcript E."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
        repaste_hotkey="F10",
    )
    controller._repaste_hotkey_registration_ok = True
    messages: list[str] = []
    controller.background_insertion_failed.connect(messages.append)
    try:
        tokens = _record_several(controller, 7)
        painted = list(overlay.states)
        for index, name in enumerate("ABCDEF"):
            inserter.now += 10.0
            controller._on_transcription_ready(
                f"transcript {name}.", request_token=tokens[index]
            )

        rows = _not_inserted_rows(overlay)
        assert len(rows) == 2, overlay.queue_updates[-1]
        assert "transcript B." in rows[0][1]
        assert "transcript E." in rows[1][1]
        assert all("Not inserted" in label for _token, label in rows)
        assert len(messages) == 2
        assert "2 transcripts are waiting to be inserted" in messages[-1]
        assert "F10" in messages[-1]
        assert "Insert transcript again" in messages[-1]
        # A transcription is still running, so nothing was painted over it.
        assert overlay.states == painted
    finally:
        controller.shutdown()
    _ = app


def test_the_re_paste_inserts_every_waiting_transcript_while_a_job_runs(
    monkeypatch, tmp_path
):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A.", "transcript C."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
    )
    busy: list[str] = []
    controller.busy_overlay_error.connect(busy.append)
    try:
        token_a, token_b, token_c, token_d = _record_several(controller, 4)
        for token, name in zip((token_a, token_b, token_c), "ABC", strict=True):
            inserter.now += 10.0
            controller._on_transcription_ready(
                f"transcript {name}.", request_token=token
            )
        assert len(_not_inserted_rows(overlay)) == 2
        painted = list(overlay.states)
        inserter.fail = set()
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert inserter.calls[-1] == ("transcript A. transcript C.", 321, "auto")
        assert _not_inserted_rows(overlay) == []
        assert [token for token, _ in overlay.queue_updates[-1]] == [token_d]
        assert overlay.states == painted
        assert busy == []
        assert controller._active_request_token == token_d
    finally:
        controller.shutdown()
    _ = app


def test_the_re_paste_of_waiting_transcripts_is_refused_while_a_recording_stops(
    monkeypatch, tmp_path
):
    """The refusal names the waiting transcripts and how to insert them.

    During a stop the recording's target snapshot is being taken; an open
    batch capture alone no longer refuses (owner's decision, 2026-10-01).
    """
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
        # Configured, but held by another program: never named as the way.
        repaste_hotkey="F10",
    )
    busy: list[str] = []
    controller.busy_overlay_error.connect(busy.append)
    try:
        token_a, _token_b = _record_several(controller, 2)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        controller._recording_stop_in_progress = True
        inserter.fail = set()
        pasted = list(inserter.calls)

        controller.repaste_last_transcript()

        assert inserter.calls == pasted
        assert len(busy) == 1, busy
        assert "Wait for the recording to start or stop" in busy[0]
        assert "1 transcript is waiting to be inserted" in busy[0]
        assert "F10" not in busy[0]
        assert len(_not_inserted_rows(overlay)) == 1
    finally:
        controller._recording_stop_in_progress = False
        controller.shutdown()
    _ = app


def test_a_paste_that_may_have_landed_is_listed_but_never_re_pasted(
    monkeypatch, tmp_path
):
    """No double paste: the keystroke went out, only the cleanup failed."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.maybe = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
    )
    try:
        token_x = _record_and_stop(controller)
        controller._on_transcription_ready("transcript X.", request_token=token_x)
        token_a, _token_b = _record_several(controller, 2)
        inserter.now += 10.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        rows = _not_inserted_rows(overlay)
        assert len(rows) == 1
        assert "Possibly inserted" in rows[0][1]
        inserter.maybe = set()
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert all("transcript A." not in call[0] for call in inserter.calls[2:])
        assert len(_not_inserted_rows(overlay)) == 1
    finally:
        controller.shutdown()
    _ = app


def test_a_not_inserted_row_is_dismissed_by_its_cancel_button_and_clear_queue(
    monkeypatch, tmp_path
):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A.", "transcript B."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
    )
    try:
        token_a, token_b, _token_c = _record_several(controller, 3)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        inserter.now += 10.0
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        rows = _not_inserted_rows(overlay)
        assert len(rows) == 2

        controller.cancel_queued_transcription(rows[0][0])

        remaining = _not_inserted_rows(overlay)
        assert len(remaining) == 1 and "transcript B." in remaining[0][1]

        controller.clear_transcription_queue()

        assert _not_inserted_rows(overlay) == []
        assert overlay.queue_updates[-1] == []
    finally:
        controller.shutdown()
    _ = app


def test_a_not_inserted_row_survives_the_next_recording_and_insert_retires_it(
    monkeypatch, tmp_path
):
    """The overlay's offer is cleared at the next recording start; the row is not.

    A foreground paste that failed shows its Error with Insert, which the
    next recording replaces. The row keeps the text visible after that, and
    the re-paste, once it succeeds, retires the row it inserted. (The Insert
    retires its own row, by identity: `test_the_overlay_insert_retires_only_
    its_own_row`.)
    """

    class FakeClipboard:
        def setText(self, text):
            pass

    monkeypatch.setattr(clipboard_copy, "_writer", FakeClipboard().setText)
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_a = _record_and_stop(controller)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        assert overlay.states[-1][0] == "Error"
        assert len(_not_inserted_rows(overlay)) == 1

        controller.start_recording()
        assert controller._insert_action_text == ""
        assert len(_not_inserted_rows(overlay)) == 1
        controller.cancel_current_action()

        inserter.fail = set()
        inserter.now += 10.0
        controller.repaste_last_transcript()

        assert inserter.calls[-1] == ("transcript A.", 321, "auto")
        assert _not_inserted_rows(overlay) == []
    finally:
        controller.shutdown()
    _ = app


def test_a_re_paste_of_waiting_transcripts_that_fails_keeps_them_and_says_so(
    monkeypatch, tmp_path
):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
    )
    busy: list[str] = []
    controller.busy_overlay_error.connect(busy.append)
    try:
        token_a, _token_b = _record_several(controller, 2)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        painted = list(overlay.states)
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert inserter.calls[-1][0] == "transcript A."
        assert len(_not_inserted_rows(overlay)) == 1
        assert overlay.states == painted
        assert len(busy) == 1
        assert "Target window focus could not be restored." in busy[0]
    finally:
        controller.shutdown()
    _ = app


def test_a_re_paste_whose_keystroke_went_out_is_never_offered_again(
    monkeypatch, tmp_path
):
    """The re-paste of waiting transcripts fails after its keystroke.

    The text is most likely in the window now. The row stays listed as
    possibly inserted, and a second press of the re-paste must not paste it a
    second time.
    """
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
    )
    try:
        token_a, _token_b = _record_several(controller, 2)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        assert "Not inserted" in _not_inserted_rows(overlay)[0][1]
        inserter.fail = set()
        inserter.maybe = {"transcript A."}
        inserter.now += 10.0

        controller.repaste_last_transcript()

        rows = _not_inserted_rows(overlay)
        assert len(rows) == 1
        assert "Possibly inserted" in rows[0][1]
        attempts = [call for call in inserter.calls if call[0] == "transcript A."]
        inserter.maybe = set()
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert [
            call for call in inserter.calls if call[0] == "transcript A."
        ] == attempts
    finally:
        controller.shutdown()
    _ = app


def test_a_waiting_insert_row_reaches_the_overlay_as_its_own_kind(
    monkeypatch, tmp_path
):
    """The overlay labels the button Dismiss for a waiting insert; the row's
    text no longer has to explain a Cancel button."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=inserter,
        immediate_background_insert=True,
    )
    try:
        token_a, token_b = _record_several(controller, 2)
        controller._on_transcription_ready("transcript A.", request_token=token_a)

        rows = overlay.queue_updates[-1]
        kinds = overlay.queue_kinds[-1]
        assert rows[0][0] == token_b
        assert kinds == [QUEUE_ROW_KIND_TRANSCRIPTION, QUEUE_ROW_KIND_UNDELIVERED]
        assert "Not inserted" in rows[1][1]
        assert "Cancel" not in rows[1][1]
    finally:
        controller.shutdown()
    _ = app


def test_a_late_partial_from_a_retired_stream_cannot_reach_a_new_stream(
    monkeypatch, tmp_path
):
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, mode="streaming")
    try:
        controller.start_recording()
        controller._stream_connect_thread.join(timeout=2)
        first_callback = controller._active_stream_transcriber.on_partial
        assert first_callback is not None
        worker = threading.Thread(target=first_callback, args=("first recording",))
        worker.start()
        worker.join(timeout=2)
        assert not worker.is_alive()

        controller.cancel_current_action()
        controller.start_recording()
        assert controller._audio_capture is not None
        app.processEvents()
        assert controller._current_streaming_partial_text() == ""
    finally:
        controller.shutdown()


def test_incomplete_stream_keeps_the_partial_and_the_full_audio(monkeypatch, tmp_path):
    recordings = tmp_path / "recordings"
    controller, _app, overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", recordings_dir=str(recordings)
    )
    controller._settings = replace(controller._settings, mode="streaming")
    warnings = []
    controller.busy_overlay_error.connect(warnings.append)
    try:
        token = _record_and_stop(controller)
        job = controller._jobs[token]
        audio, _settings = controller._request_audio_by_token[token]
        provider = FakeStreamingTranscriber(
            stop_raises=IncompleteStreamError(
                "Final audio was not acknowledged.", "The start"
            )
        )
        controller._finalize_stream_worker(token, provider, job)

        [entry] = history.load()
        assert entry.text == "The start"
        assert Path(entry.source_audio_path).read_bytes() == audio
        assert overlay.states[-1] == (
            "Error",
            "Streaming stopped early. Partial transcript: The start",
        )
        assert len(warnings) == 1
        assert "Final audio was not acknowledged." in warnings[0]
    finally:
        controller.shutdown()


@pytest.mark.parametrize("provider_text", ["The start", ""])
def test_preconnect_overflow_keeps_the_full_recording(
    monkeypatch, tmp_path, provider_text
):
    controller, _app, overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        recordings_dir=str(tmp_path / "recordings"),
    )
    controller._settings = replace(controller._settings, mode="streaming")
    chunk = b"\x12\x00"
    full_recording = wav_bytes(np.full(4, 0.125, dtype=np.float32))
    connecting = threading.Event()
    allow_connect = threading.Event()
    flushing = threading.Event()
    allow_flush = threading.Event()
    warnings = []
    controller.busy_overlay_error.connect(warnings.append)

    class BackpressuredProvider(FakeStreamingTranscriber):
        def start_stream(self, on_partial=None, on_error=None):
            connecting.set()
            assert allow_connect.wait(5)

        def push_audio_chunk(self, data, *, block_timeout_s=None):
            if not self.chunks:
                flushing.set()
                assert allow_flush.wait(5)
            self.chunks.append(data)

        def stop_stream(self):
            return provider_text if len(self.chunks) > 1 else "Next transcript"

    provider = BackpressuredProvider()
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber", lambda *_a, **_k: provider
    )
    monkeypatch.setattr(
        "stt_app.controller.STREAMING_PRECONNECT_BUFFER_MAX_BYTES", len(chunk)
    )
    try:
        controller.start_recording()
        assert connecting.wait(3)
        capture = controller._audio_capture
        capture._wav_bytes = full_recording
        capture.chunk_callback(chunk)
        allow_connect.set()
        assert flushing.wait(3)
        capture.chunk_callback(chunk)
        capture.chunk_callback(chunk)  # The connect worker has not made room.
        assert controller._stream_preconnect_dropped
        controller.stop_recording()
        allow_flush.set()
        worker, args, _kwargs = controller._executor.calls.pop()
        worker(*args)

        assert provider.chunks == [chunk, chunk]
        assert overlay.states[-1][0] == "Error"
        if provider_text:
            [entry] = history.load()
            assert entry.text == provider_text
            assert Path(entry.source_audio_path).read_bytes() == full_recording
            assert len(warnings) == 1
            assert "buffer" in warnings[0]
        else:
            assert "buffer" in overlay.states[-1][1]
            assert (
                controller._last_recording_store.selectable_path().read_bytes()
                == full_recording
            )
            assert not history.load()

        provider.chunks.clear()
        controller.start_recording()
        controller._stream_connect_thread.join(timeout=3)
        controller._audio_capture.chunk_callback(chunk)
        controller.stop_recording()
        worker, args, _kwargs = controller._executor.calls.pop()
        worker(*args)
        assert overlay.states[-1] == ("Done", "Next transcript")
        assert sum("buffer" in warning for warning in warnings) == bool(provider_text)
    finally:
        allow_connect.set()
        allow_flush.set()
        controller.shutdown()


def test_cancel_during_pending_stream_finalize_unblocks_recording(
    monkeypatch,
    tmp_path,
):
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, mode="streaming")

    controller.start_recording()
    controller.stop_recording()
    token = controller._active_request_token
    assert controller._streaming_recording is True

    controller.cancel_current_action()

    assert controller._streaming_recording is False
    assert controller._active_request_token is None
    assert overlay.states[-1] == ("Done", "Transcription canceled.")

    # The next recording must start instead of waiting forever on the
    # canceled finalize ("Streaming transcript is still finalizing.").
    captures_before = len(FakeCapture.instances)
    controller.toggle_recording()
    assert controller._audio_capture is not None
    assert len(FakeCapture.instances) == captures_before + 1

    # A finalize transcript that still arrives stays history-only and must
    # not reset the new live session.
    controller._on_transcription_ready("stream final", request_token=token)
    assert [e.text for e in history.load()] == ["stream final"]
    assert inserter.calls == []
    assert controller._audio_capture is not None
    assert controller._streaming_recording is True
    controller.shutdown()
    _ = app


def test_cancel_stream_finalize_queue_row_unblocks_recording(
    monkeypatch,
    tmp_path,
):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, mode="streaming")

    controller.start_recording()
    controller.stop_recording()
    token = controller._active_request_token

    controller.cancel_queued_transcription(token)

    assert controller._streaming_recording is False
    assert overlay.states[-1] == ("Done", "Transcription canceled.")

    controller.toggle_recording()
    assert controller._audio_capture is not None
    controller.shutdown()
    _ = app


def test_streaming_cancel_flushes_deferred_background_insert(
    monkeypatch,
    tmp_path,
):
    controller, app, _overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    # Recorded for another window: a result for the stream's own window would
    # go ahead of the stream at once instead of waiting for it.
    focus.captured = 111
    token_a = _record_and_stop(controller)
    focus.captured = 987
    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)
    assert controller._deferred_background_results
    assert inserter.calls == []

    # Canceling the live streaming session removes the capture that blocked
    # A's insert; the deferred result must be delivered, not left pending.
    controller.cancel_current_action()

    assert controller._audio_capture is None
    assert controller._streaming_recording is False
    assert controller._deferred_background_results == []
    assert token_a not in controller._jobs
    assert inserter.calls == [("transcript A", 321, "auto")]
    assert [e.text for e in history.load()] == ["transcript A"]
    controller.shutdown()
    _ = app


def test_stream_runtime_failure_flushes_deferred_background_insert(
    monkeypatch,
    tmp_path,
):
    controller, app, overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    # Recorded for another window: a result for the stream's own window would
    # go ahead of the stream at once instead of waiting for it.
    focus.captured = 111
    token_a = _record_and_stop(controller)
    focus.captured = 987
    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)
    assert controller._deferred_background_results

    controller._on_stream_runtime_failed(
        controller._stream_session_token, "stream died"
    )

    assert controller._audio_capture is None
    assert controller._deferred_background_results == []
    assert token_a not in controller._jobs
    assert inserter.calls == [("transcript A", 321, "auto")]
    assert [e.text for e in history.load()] == ["transcript A"]
    assert overlay.states[-1][0] == "Error"
    controller.shutdown()
    _ = app


def test_stream_runtime_failure_keeps_the_partial_transcript(monkeypatch, tmp_path):
    """An explicit abort deliberately keeps what was already transcribed. A
    dying stream runtime must too: otherwise the text exists only as the part
    already pasted into the target window, with nothing in history and nothing
    for the overlay Copy action."""
    controller, app, overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    controller._stream_text_state.live_text = "half a sentence already spoken"

    controller._on_stream_runtime_failed(
        controller._stream_session_token, "stream died"
    )

    assert [e.text for e in history.load()] == ["half a sentence already spoken"]
    assert controller._last_transcript == "half a sentence already spoken"
    assert overlay.states[-1][0] == "Error"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("ending", ["runtime failure", "cancel"])
def test_unsaved_stream_partial_prompts_on_quit_without_an_insert_offer(
    monkeypatch, tmp_path, ending
):
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    partial = "half a sentence already spoken"

    def refuse_history(*_args, **_kwargs):
        raise OSError("history is read-only")

    try:
        with monkeypatch.context() as fault:
            fault.setattr(history, "add_entry", refuse_history)
            controller._settings = replace(controller._settings, mode="streaming")
            controller.start_recording()
            controller._stream_text_state.live_text = partial
            controller._stream_text_state.committed_text = "half a sentence"

            if ending == "runtime failure":
                controller._on_stream_runtime_failed(
                    controller._stream_session_token, "stream died"
                )
            else:
                controller.cancel_current_action()

        assert history.load() == []
        assert controller._last_transcript == partial
        assert controller._insert_action_text == ""
        assert controller._undelivered_inserts == []
        assert inserter.calls == []
        work = controller.quit_pending_work()
        assert work.asks_before_quit
        assert work.has_unsaved_transcripts
        assert not work.can_wait
        assert work.not_inserted == 0
        assert overlay.copy_text == partial

        new_entry = controller._append_transcript_history(
            "A later transcript.", controller._settings, "batch"
        )
        assert new_entry is not None
        controller._set_last_transcript(new_entry.text, new_entry)
        assert not controller.quit_pending_work().asks_before_quit
    finally:
        controller.shutdown()
    _ = app


def test_stream_runtime_failure_always_tears_down_the_capture(monkeypatch, tmp_path):
    """Release the microphone and transcriber even when no text is available."""
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    capture = controller._audio_capture
    assert capture is not None
    controller._on_stream_runtime_failed(
        controller._stream_session_token, "stream died"
    )

    assert controller._audio_capture is None
    assert capture.stopped is True
    assert controller._active_stream_transcriber is None
    assert overlay.states[-1][0] == "Error"
    controller.shutdown()
    _ = app


def test_background_failure_keeps_live_recording_session(monkeypatch, tmp_path):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    reported: list[str] = []
    controller.background_transcription_failed.connect(reported.append)

    token_a = _record_and_stop(controller)
    controller.start_recording()

    controller._on_transcription_failed("provider down", request_token=token_a)

    assert overlay.states[-1][0] == "Listening"
    assert controller._audio_capture is not None
    assert token_a not in controller._jobs
    # The failed job's audio stays available for a manual retry.
    assert controller._last_failed_wav_bytes == b"RIFF"
    # The live session keeps the overlay, but the failure is still reported and
    # names the recording it belongs to.
    assert len(reported) == 1
    assert "provider down" in reported[0]
    assert "Recording " in reported[0]
    assert "Retry" in reported[0]
    controller.shutdown()
    _ = app


def test_background_failure_is_shown_when_no_session_owns_the_overlay(
    monkeypatch,
    tmp_path,
):
    """An idle overlay must show the failure instead of staying silent."""
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="history"
    )
    reported: list[str] = []
    controller.background_transcription_failed.connect(reported.append)

    token_a = _record_and_stop(controller)
    _record_and_stop(controller)
    # The newer job already delivered, so nothing owns the overlay any more
    # when the older queued job finally fails.
    controller._active_request_token = None

    controller._on_transcription_failed("provider down", request_token=token_a)

    assert len(reported) == 1
    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "provider down" in detail
    controller.shutdown()
    _ = app


def test_clear_queue_reflects_foreground_cancel_in_overlay(monkeypatch, tmp_path):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    assert overlay.states[-1][0] == "Processing"

    controller.clear_transcription_queue()

    job = controller._jobs.get(token_a)
    assert job is not None and job.aborting is True
    assert overlay.queue_updates[-1] == []
    # The canceled foreground job must not leave a stale "Processing" state.
    assert overlay.states[-1] == ("Done", "Transcription canceled.")
    controller.shutdown()
    _ = app


def test_reload_settings_defers_transcriber_cache_reset_during_active_job(
    monkeypatch,
    tmp_path,
):
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    sentinel = object()
    closed: list[object] = []
    monkeypatch.setattr(controller, "_close_cached_transcriber", closed.append)
    monkeypatch.setattr(
        controller,
        "_get_or_create_transcriber",
        lambda _settings: sentinel,
    )
    runtime_lease = controller._acquire_transcriber_runtime(controller.settings)
    controller._transcriber_cache = sentinel
    controller._transcriber_cache_key = controller._transcriber_identity(
        controller.settings
    )

    # Saving a setting the runtime is built from, while the job is active,
    # must not close the runtime now.
    controller._settings_store._settings = replace(
        controller.settings, model_size="large-v3"
    )
    controller.reload_settings(re_register_hotkey=False)

    assert controller._pending_transcriber_cache_reset is True
    assert controller._transcriber_cache is sentinel
    assert closed == []

    # Releasing the actual runtime lease applies the deferred reset before a
    # later transcriber can be built.
    runtime_lease.release()

    assert closed == [sentinel]
    assert controller._pending_transcriber_cache_reset is False
    assert controller._transcriber_cache is None
    controller.shutdown()
    _ = app


def test_empty_batch_transcript_is_a_retryable_error(monkeypatch, tmp_path):
    """A model that returns no text is not 'no speech' and must not vanish."""
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._last_transcript = "previous transcript"

    token = _record_and_stop(controller)
    controller._on_transcription_ready("   ", request_token=token)

    assert overlay.states[-1][0] == "Error"
    assert "no text" in overlay.states[-1][1].lower()
    assert "Retry" in overlay.states[-1][1]
    assert controller._last_failed_wav_bytes == b"RIFF"
    assert controller._last_transcript == "previous transcript"
    assert inserter.calls == []
    assert history.load() == []
    assert token not in controller._jobs
    controller.shutdown()
    _ = app


def test_empty_background_transcript_is_reported(monkeypatch, tmp_path):
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    reported: list[str] = []
    controller.background_transcription_failed.connect(reported.append)

    token_a = _record_and_stop(controller)
    controller.start_recording()
    controller._on_transcription_ready("", request_token=token_a)

    assert overlay.states[-1][0] == "Listening"
    assert controller._audio_capture is not None
    assert token_a not in controller._jobs
    assert controller._last_failed_wav_bytes == b"RIFF"
    assert inserter.calls == []
    assert history.load() == []
    assert len(reported) == 1
    assert "no text" in reported[0].lower()
    assert "Retry" in reported[0]
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("label", "texts", "expected"),
    [
        ("no whitespace at either boundary", ["one", "two"], "one two"),
        ("a trailing space on the left", ["one ", "two"], "one two"),
        ("a leading space on the right", ["one", " two"], "one two"),
        ("a newline boundary", ["one\n", "two"], "one\ntwo"),
        ("an empty result in the middle", ["one", "", "two"], "one two"),
        ("a single result", ["only"], "only"),
        ("nothing at all", [], ""),
    ],
)
def test_joining_queued_transcripts_never_doubles_a_boundary(label, texts, expected):
    """One space between messages, and only where there is not one already.

    This is the only path that joins separate completed queue messages, and
    every other insert path passes its text through untouched -- so a space
    added unconditionally here shows up as a double space in the document
    with nothing else to blame.
    """
    assert _join_transcripts(texts) == expected, label


def test_current_window_insertion_coalesces_results_aimed_at_different_targets(
    monkeypatch, tmp_path
):
    """With `insert_target=current_window` every result goes to one place.

    Each separate paste is its own clipboard set/paste/restore cycle and thus
    its own race window against the target application, which is what the
    coalescing exists to avoid. The grouping key is the *recording's* captured
    target, so without `single_group` two recordings made in different windows
    still produced two pastes even though both were about to be aimed at
    whatever is focused now.
    """
    controller, app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, insert_target="current_window")

    # Two recordings that both finish while a third is running, so both are
    # deferred and flushed together -- the only path that coalesces. Each is
    # made in a *different* window, which is what the per-target grouping keys
    # on and what `single_group` has to override.
    token_a = _record_and_stop(controller)

    focus.captured = 111
    focus.captured_focus = 222
    focus.captured_caret = 333
    controller.start_recording()
    controller._on_transcription_ready("transcript A", request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token

    focus.captured = 555
    focus.captured_focus = 666
    focus.captured_caret = 777
    controller.start_recording()
    controller._on_transcription_ready("transcript B", request_token=token_b)
    controller.stop_recording()
    token_c = controller._active_request_token
    assert (
        controller._jobs[token_a].target_signature
        != controller._jobs[token_b].target_signature
    ), "the two recordings captured the same window, so nothing is coalesced"

    controller._on_transcription_ready("transcript C", request_token=token_c)

    pastes = [call[0] for call in inserter.calls if "transcript" in call[0]]
    # The foreground result C shares the one target as well, so it joins the
    # deferred paste instead of following it as a second clipboard write.
    assert pastes == ["transcript A transcript B transcript C"], (
        f"the deferred results were not coalesced into one paste: {pastes}"
    )
    controller.shutdown()
    _ = app


def _streaming_controller_with_live_text(
    monkeypatch, tmp_path, text, *, engine="local", finalize=True, previous_text=""
):
    """A streaming session with live text, optionally waiting for its finalize."""
    controller, app, overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    if previous_text:
        entry = controller._append_transcript_history(
            previous_text, controller._settings, "batch"
        )
        controller._set_last_transcript(previous_text, entry)
    controller._settings = replace(
        controller._settings,
        mode="streaming",
        engine=engine,
        model_size=NEMOTRON_MODEL_SIZE,
    )
    controller._stream_finalize_executor = DeferredExecutor()
    controller.start_recording()
    # What the provider has delivered so far -- the only in-app copy of the
    # dictation while the finalize is in flight.
    controller._on_transcription_partial(text)
    if not finalize:
        return controller, app, overlay, inserter, focus, history
    controller.stop_recording()

    class _CancellableFuture:
        """The finalize worker has been submitted but has not started.

        `DeferredExecutor.submit` returns None, so `_request_job_stop` would
        take its "already running" branch and never reach the terminal
        handling -- the opposite of the case this models.
        """

        def cancel(self):
            return True

    job = controller._jobs.get(controller._active_request_token)
    assert job is not None
    job.future = _CancellableFuture()
    return controller, app, overlay, inserter, focus, history


@pytest.mark.parametrize(
    "cancel",
    [
        pytest.param(
            lambda c, token: c.cancel_current_action(), id="cancel-button-or-hotkey"
        ),
        pytest.param(
            lambda c, token: c.cancel_queued_transcription(token), id="queue-row-x"
        ),
        pytest.param(lambda c, _token: c.clear_transcription_queue(), id="clear-queue"),
    ],
)
def test_cancelling_a_pending_stream_finalize_keeps_the_dictation(
    monkeypatch, tmp_path, cancel
):
    """One second earlier the same press saved the text; here it destroyed it.

    `_request_job_stop` cleared the streaming session state to unblock the
    next recording, and that state held the only in-app copy: the worker then
    takes its `canceled_before_start` arm and calls `abort_stream()` rather
    than `stop_stream()`, so the provider never returns the text either.
    """
    spoken = "hallo das ist ein langer diktattext"
    controller, app, _overlay, _inserter, _focus, history = (
        _streaming_controller_with_live_text(monkeypatch, tmp_path, spoken)
    )
    token = controller._active_request_token

    cancel(controller, token)

    assert [e.text for e in history.load()] == [spoken], (
        "the whole dictation was discarded by the cancel"
    )
    assert controller._last_transcript == spoken, "Copy had nothing to offer"
    assert controller._streaming_recording is False
    controller.shutdown()
    _ = app


def test_a_finalize_that_still_delivers_writes_only_one_history_entry(
    monkeypatch, tmp_path
):
    """The stash must never become a second entry for one dictation."""
    controller, app, _overlay, _inserter, _focus, history = (
        _streaming_controller_with_live_text(monkeypatch, tmp_path, "teil eins")
    )
    token = controller._active_request_token

    controller._on_transcription_ready("teil eins und zwei", request_token=token)

    assert [e.text for e in history.load()] == ["teil eins und zwei"]
    controller.shutdown()
    _ = app


def test_a_finalize_the_worker_had_already_started_also_keeps_its_partial(
    monkeypatch, tmp_path
):
    """The other half of the cancel race: the worker was past its check.

    It then calls `abort_stream()` from its `canceled_before_start` arm and
    emits `canceled`, so no text arrives that way either.
    """
    spoken = "der zweite lange diktattext"
    controller, app, _overlay, _inserter, _focus, history = (
        _streaming_controller_with_live_text(monkeypatch, tmp_path, spoken)
    )
    token = controller._active_request_token
    controller._jobs[token].future = None  # `future.cancel()` returns False

    controller.cancel_current_action()
    assert [e.text for e in history.load()] == [], "written before the worker ended"

    controller._on_transcription_canceled_result(token)

    assert [e.text for e in history.load()] == [spoken]
    assert controller._last_transcript == spoken
    controller.shutdown()
    _ = app


def test_quit_sees_a_sealed_partial_before_the_cancel_callback(monkeypatch, tmp_path):
    controller, _app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, "earlier words", engine="soniox"
        )
    )
    try:
        token = controller._active_request_token
        controller._jobs[token].future = None
        controller.cancel_current_action()
        work = controller.quit_pending_work()
        assert work.asks_before_quit and work.has_unsaved_transcripts
        assert work.can_wait
        assert not inserter.calls
        controller._on_transcription_canceled_result(token)
        assert [entry.text for entry in history.load()] == ["earlier words"]
        assert not controller.quit_pending_work().has_unsaved_transcripts
    finally:
        controller.shutdown()


def test_refused_stashed_partial_stays_copyable_during_new_capture(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, "earlier words", engine="soniox"
        )
    )
    notices = []
    controller.unsaved_background_result.connect(
        lambda token, text: notices.append((token, text))
    )
    monkeypatch.setattr(history, "add_entry", lambda *_: False)
    try:
        token = controller._active_request_token
        controller._jobs[token].future = None
        controller.cancel_current_action()
        controller._settings = replace(
            controller._settings, mode="batch", engine="local"
        )
        controller.start_recording()
        controller._on_transcription_canceled_result(token)
        assert notices == [(token, "earlier words")]
        assert controller.quit_pending_work().has_unsaved_transcripts
        assert not inserter.calls
    finally:
        controller.shutdown()


@pytest.mark.parametrize(
    "newer_result_delivered", [False, True], ids=["listening", "done"]
)
@pytest.mark.parametrize(
    "post_stop", [False, True], ids=["live-partial", "stop-partial"]
)
def test_a_cancelled_finalize_saves_its_partial_without_taking_a_newer_target(
    monkeypatch, tmp_path, newer_result_delivered, post_stop
):
    partial = "earlier live words"
    controller, _app, overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, partial, engine="soniox"
        )
    )
    try:
        token = controller._active_request_token
        # The remote worker cannot be canceled before start. The next batch
        # job can finish on its own executor while this worker unwinds.
        controller._jobs[token].future = None
        if post_stop:
            partial = "earlier live words received while finalizing"
            controller._on_stream_partial_result(
                controller._stream_session_token, partial
            )
        controller.cancel_current_action()

        controller._settings = replace(
            controller._settings, mode="batch", engine="local"
        )
        controller.start_recording()
        if newer_result_delivered:
            controller.stop_recording()
            controller._on_transcription_ready(
                "newer batch result", request_token=controller._active_request_token
            )
        expected_state = "Done" if newer_result_delivered else "Listening"
        assert overlay.states[-1][0] == expected_state

        controller._on_transcription_canceled_result(token)

        assert overlay.states[-1][0] == expected_state
        assert [entry.text for entry in history.load()] == (
            ["newer batch result", partial] if newer_result_delivered else [partial]
        )
        if newer_result_delivered:
            assert controller._last_history_entry.text == "newer batch result"
            controller.repaste_last_transcript()
            assert [call[0] for call in inserter.calls] == ["newer batch result"] * 2
        else:
            assert controller._last_transcript == ""
            assert controller._last_history_entry is None
    finally:
        controller.shutdown()


def test_a_worker_that_delivered_text_does_not_also_write_the_stash(
    monkeypatch, tmp_path
):
    """The other half of the cancel race, when `stop_stream()` did return text.

    `future.cancel()` fails once the worker is past its `aborting` check, so
    it stops the stream normally and its transcript arrives in the background.
    Leaving the stash set then wrote a second history entry for one dictation.
    """
    controller, app, _overlay, _inserter, _focus, history = (
        _streaming_controller_with_live_text(monkeypatch, tmp_path, "teil eins")
    )
    token = controller._active_request_token
    controller._jobs[token].future = None  # `future.cancel()` returns False

    controller.cancel_current_action()
    assert controller._jobs[token].stashed_partial == "teil eins"

    controller._on_transcription_ready("teil eins und zwei", request_token=token)

    assert [e.text for e in history.load()] == ["teil eins und zwei"]
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "result_before_quit", [False, True], ids=["pending", "delivered"]
)
def test_quit_after_cancel_keeps_one_stream_transcript(
    monkeypatch, tmp_path, result_before_quit
):
    partial, final = "words before cancel", "words before cancel and a final tail"
    controller, _app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, partial, engine="soniox"
        )
    )
    try:
        token = controller._active_request_token
        controller._jobs[token].future = None  # The worker has already started.
        controller.cancel_current_action()
        assert [entry.text for entry in history.load()] == []
        # The captured words still need a history write. Cancel does not
        # authorize discarding them if Quit wins the final callback.
        pending = controller.quit_pending_work()
        assert pending.asks_before_quit and pending.has_unsaved_transcripts
        assert pending.can_wait

        if result_before_quit:
            controller._on_transcription_ready_result(token, final)
        controller.shutdown()
        if not result_before_quit:
            controller._on_transcription_ready_result(token, final)
        controller.shutdown()

        assert [entry.text for entry in history.load()] == [
            final if result_before_quit else partial
        ]
        assert inserter.calls == []
        assert controller._last_transcript == ""
    finally:
        controller.shutdown()


@pytest.mark.parametrize("cancel", [False, True], ids=["finalizing", "canceled"])
@pytest.mark.parametrize("partial", ["", "live words"], ids=["no-partial", "partial"])
def test_quit_saves_finished_stream_before_qt_delivers_it(
    monkeypatch, tmp_path, cancel, partial
):
    final = "finished words and a final tail"
    controller, app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, partial, engine="soniox"
        )
    )
    token = controller._active_request_token
    controller._jobs[token].future = None
    entered_stop = threading.Event()
    finish_stop = threading.Event()

    def stop_stream():
        entered_stop.set()
        assert finish_stop.wait(3)
        return final

    worker_fn, args, kwargs = controller._stream_finalize_executor.calls[0]
    monkeypatch.setattr(args[1], "stop_stream", stop_stream)
    worker = threading.Thread(target=worker_fn, args=args, kwargs=kwargs)
    worker.start()
    try:
        assert entered_stop.wait(3)
        if cancel:
            controller.cancel_current_action()
        finish_stop.set()
        worker.join(3)
        assert not worker.is_alive()
        # The worker emitted a queued Qt signal. Quit before that Qt turn.
        assert history.load() == []
        controller.shutdown()
        app.processEvents()
        assert [entry.text for entry in history.load()] == [final]
        assert controller._unfinished_recording_store.list_recordings() == []
        assert inserter.calls == []
    finally:
        finish_stop.set()
        worker.join(3)
        controller.shutdown()


@pytest.mark.parametrize("finalize", [False, True], ids=["open", "finalizing"])
def test_quit_keeps_latest_stream_partial_and_unfinished_audio(
    monkeypatch, tmp_path, finalize
):
    live, finalizing = "words while recording", "more words after the stop"
    controller, _app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, live, engine="soniox", finalize=finalize
        )
    )
    try:
        if finalize:
            controller._on_stream_partial_result(
                controller._stream_session_token, finalizing
            )
        controller.shutdown()

        assert [entry.text for entry in history.load()] == [
            finalizing if finalize else live
        ]
        assert len(controller._unfinished_recording_store.list_recordings()) == 1
        assert inserter.calls == []
    finally:
        controller.shutdown()


def test_a_cancelled_stream_does_not_take_back_an_edited_result(monkeypatch, tmp_path):
    previous, edited, partial = "previous result", "edited result", "stream words"
    controller, _app, overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, partial, engine="soniox", previous_text=previous
        )
    )
    try:
        token = controller._active_request_token
        controller._jobs[token].future = None
        controller.cancel_current_action()
        monkeypatch.setattr(
            "stt_app.transcript_edit_dialog.TranscriptEditDialog.get_text",
            staticmethod(lambda _parent, _text: edited),
        )
        assert controller.edit_last_transcript()
        controller._on_transcription_canceled_result(token)

        assert [entry.text for entry in history.load()] == [edited, partial]
        assert overlay.states[-1] == ("Done", edited)
        assert controller._last_history_entry.text == edited
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [edited]
    finally:
        controller.shutdown()


@pytest.mark.parametrize("finished_state", ["Done", "Error"])
def test_the_preload_poll_does_not_paint_over_a_finished_result(
    monkeypatch, tmp_path, finished_state
):
    """The poll repaints the overlay every 600 ms while a model loads, and it
    only checked for an active *recording*. A preload running while a queued
    transcription finished -- the user changes the model in Settings while one
    is still in flight -- therefore replaced the transcript, or the failure
    reason plus the Retry/Insert action that is the only way to recover the
    recording, with "Loading model...". `_overlay_session_active` cannot see
    this either: a delivered result has already cleared its request token.
    """
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._overlay.set_state(finished_state, "the transcript the user needs")
    before = len(overlay.states)

    class _RunningPreload:
        @staticmethod
        def done() -> bool:
            return False

    controller._preload_future = _RunningPreload()
    controller._on_preload_progress_poll()

    assert len(overlay.states) == before, (
        f"the poll overwrote the {finished_state} state with {overlay.states[-1]!r}"
    )
    controller._preload_future = None
    controller.shutdown()
    _ = app


def test_the_preload_poll_still_reports_progress_over_idle(monkeypatch, tmp_path):
    """The other half: replacing Idle with the load progress is the whole point
    of the poll, so the guard must not stop that."""
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._overlay.set_state("Idle", "Idle.")

    class _RunningPreload:
        @staticmethod
        def done() -> bool:
            return False

    controller._preload_future = _RunningPreload()
    controller._on_preload_progress_poll()

    assert overlay.states[-1][0] == "Processing"
    controller._preload_future = None
    controller.shutdown()
    _ = app


def test_a_cancel_does_not_paint_over_a_transcript_that_could_not_be_pasted(
    monkeypatch, tmp_path
):
    """Cancel flushes the deferred inserts on purpose, and an insert failing in
    that flush paints an Error carrying the transcript and the Insert action --
    the only way left to get the text into the document. "Nothing to cancel."
    then replaced both, one statement later, and the transcript existed only in
    history and a tray notification.
    """
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    token = _record_and_stop(controller)
    # A newer recording takes over, so the older result is delivered in the
    # background -- and deferred, because a capture is running.
    controller.start_recording()
    inserter.should_fail = True
    controller._on_transcription_ready("der ganze diktierte text", request_token=token)
    assert controller._deferred_background_results, "the result was not deferred"
    controller.stop_recording()
    assert controller._deferred_background_results, "it was delivered too early"

    # Cancel the now-active transcription. That flush is what fails to paste.
    controller.cancel_current_action()

    assert overlay.states[-1][0] == "Error", (
        f"the cancel message replaced the failure report: {overlay.states[-1]!r}"
    )
    assert "der ganze diktierte text" in overlay.states[-1][1]
    assert any("der ganze diktierte text" in e.text for e in history.load())
    controller.shutdown()
    _ = app


def _streaming_session_with_a_pending_finalize(controller):
    """Submit a streaming finalize on the deferred executor."""
    controller._settings = replace(controller._settings, mode="streaming")
    token = _record_and_stop(controller)
    return controller._jobs[token]


def test_a_dying_runtime_stashes_the_partial_for_a_finalize_that_delivers_nothing(
    monkeypatch, tmp_path
):
    """ "A finalize will deliver this" is not "a finalize did deliver".

    The guard exists so one dictation does not get two history entries, and it
    is right about that. But the reset that follows wiped the live text, and
    the rescue in `_on_transcription_ready` reads that same emptied state -- so
    a finalize that then returned nothing left the whole dictation nowhere at
    all. Stash it on the job, exactly as `_request_job_stop` already does:
    `_finish_transcription_job` writes a stash that nothing cleared, and every
    path that delivers real text clears it first.
    """
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    job = _streaming_session_with_a_pending_finalize(controller)
    controller._stream_text_state.live_text = "ein ganzer satz den ich diktiert habe"

    # Exercise the defensive failure path directly. The provider's error
    # signal normally lets the finalize report on its own after Stop.
    controller._on_transcription_failed("stream died")

    assert job.stashed_partial == "ein ganzer satz den ich diktiert habe", (
        "the partial was dropped instead of handed to the pending finalize"
    )
    assert [e.text for e in history.load()] == [], "it was written twice"

    # The finalize now delivers nothing, which is exactly when the stash is
    # the only remaining copy.
    controller._release_stream_job_runtime(job, abort=True)
    controller._finish_transcription_job(job.token)

    assert [e.text for e in history.load()] == ["ein ganzer satz den ich diktiert habe"]
    controller.shutdown()
    _ = app


def test_a_dying_runtime_leaves_a_pending_finalize_its_committed_text(
    monkeypatch, tmp_path
):
    """The reset must not empty what the finalize will be measured against.

    With `committed_text` cleared and `_active_session_mode` flipped to
    "batch", `_on_transcription_ready` took the batch branch and pasted the
    whole dictation on top of the text already inserted live. The streaming
    branch would have done the same: `finalize_append_only` computes its
    insertion against that same emptied `committed_text`.
    """
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    job = _streaming_session_with_a_pending_finalize(controller)
    controller._stream_text_state.live_text = "das ist ein laengerer"
    controller._stream_text_state.committed_text = "das ist ein laengerer"

    controller._on_transcription_failed("stream died")

    assert controller._active_session_mode == "streaming", (
        "the pending finalize will now be delivered as a batch result"
    )
    assert controller._stream_committed_text == "das ist ein laengerer", (
        "the finalize will now compute its insertion against an empty prefix"
    )
    insertion, _final = controller._stream_text_state.finalize_append_only(
        "das ist ein laengerer diktierter satz"
    )
    assert insertion == " diktierter satz", (
        f"the whole dictation would be pasted a second time: {insertion!r}"
    )
    controller._release_stream_job_runtime(job, abort=True)
    controller.shutdown()
    _ = app


def test_a_dying_runtime_with_no_finalize_still_resets_the_session(
    monkeypatch, tmp_path
):
    """Only a pending finalize can retain the session text.

    With nothing in flight the partial goes straight to history and the
    session must be fully cleared, or the next dictation starts on the last
    one's committed prefix.
    """
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    controller._stream_text_state.live_text = "halber satz"
    controller._stream_text_state.committed_text = "halber satz"

    controller._on_stream_runtime_failed(
        controller._stream_session_token, "stream died"
    )

    assert [e.text for e in history.load()] == ["halber satz"]
    assert controller._active_session_mode == "batch"
    assert controller._stream_committed_text == ""
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "during_stop",
    [pytest.param(False, id="socket-error"), pytest.param(True, id="stop")],
)
def test_a_stream_failure_preserves_its_own_text_beside_a_deferred_insert(
    monkeypatch, tmp_path, during_stop
):
    controller, app, overlay, inserter, focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=PacedTextInserter()
    )
    try:
        first = _record_and_stop(controller)
        controller._on_transcription_ready_result(first, "Previous batch.")

        controller._settings = replace(
            controller._settings, engine="soniox", mode="streaming"
        )
        controller._stream_finalize_executor = DeferredExecutor()
        controller.start_recording()
        controller._stream_connect_thread.join(3)
        controller.stop_recording()
        earlier = controller._jobs[controller._active_request_token]
        finalize, args, kwargs = controller._stream_finalize_executor.calls[0]
        finalize(*args, **kwargs)
        assert earlier.insertion_deferred
        assert earlier.source_recording_id

        focus.captured = focus.current = 111
        focus.captured_focus = focus.current_focus = 222
        focus.captured_caret = focus.current_caret = 333
        controller.start_recording()
        controller._stream_connect_thread.join(3)
        capture = controller._audio_capture
        runtime = controller._active_stream_transcriber
        assert capture is not None and runtime is not None
        assert earlier.insertion_deferred

        # The earlier result stays queued in another window even after the
        # restore window elapses. The new session fails with known partial text.
        inserter.now += CLIPBOARD_RESTORE_DELAY_S
        controller._on_paste_pace_timeout()
        assert earlier.insertion_deferred
        partial = "New session preview."
        if during_stop:
            original_stop = capture.stop

            def reject_chunk(_chunk):
                raise RuntimeError("queue full")

            def stop(*, drain):
                def deliver_late_audio():
                    runtime.on_partial(partial)
                    capture.chunk_callback(b"late audio")

                worker = threading.Thread(target=deliver_late_audio)
                worker.start()
                worker.join(3)
                assert not worker.is_alive()
                return original_stop(drain=drain)

            monkeypatch.setattr(runtime, "push_audio_chunk", reject_chunk)
            monkeypatch.setattr(capture, "stop", stop)
            controller.stop_recording()
        else:
            runtime.on_partial(partial)
            runtime.on_error("socket died")
        app.processEvents()

        failed_id = controller._last_failed_recording_id
        assert failed_id and failed_id != earlier.source_recording_id
        entries = history.load()
        assert [entry.text for entry in entries] == [
            "Previous batch.",
            "stream final",
            partial,
        ]
        assert entries[1].source_recording_id == earlier.source_recording_id
        assert entries[2].source_recording_id == failed_id
        assert controller._last_transcript == partial
        assert overlay.states[-1][0] == "Error"
        assert [call[0] for call in inserter.calls] == [
            "Previous batch.",
            "stream final",
        ]
    finally:
        controller.shutdown()


def test_an_older_batch_keeps_its_own_history_settings_after_a_stream_fails(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", engine="openai", language_mode="en"
    )
    try:
        batch = _record_and_stop(controller)
        first = controller._jobs[batch]
        controller._settings = replace(
            controller._settings, engine="soniox", mode="streaming", language_mode="de"
        )
        controller.start_recording()
        controller._stream_connect_thread.join(3)
        runtime = controller._active_stream_transcriber
        assert runtime is not None and runtime.on_error is not None
        runtime.on_error("socket died")

        controller._on_transcription_ready_result(batch, "Older batch.")

        (entry,) = history.load()
        assert entry.source_recording_id == first.source_recording_id
        assert (entry.engine, entry.model, entry.mode) == (
            "openai",
            first.model,
            "batch",
        )
        assert [call[0] for call in inserter.calls] == ["Older batch."]
    finally:
        controller.shutdown()


def test_a_background_failure_gives_the_active_token_back(monkeypatch, tmp_path):
    """The one terminal handler that kept the token of a job it just buried.

    A job is delivered as *background* while it is still the active token
    whenever a newer recording is running, which is precisely the window this
    covers. Both sibling terminal handlers clear a matching token; this arm
    did not, so the token outlived the job. If the new recording then submits
    nothing -- silence-gated, cancelled, a watchdog abort -- it is never
    cleared again for the rest of the session, and it is read by two places:
    `_should_defer_background_insertion` defers every later queued transcript
    forever, and `_overlay_session_active` answers True forever, which is what
    makes `show_idle_status` swallow a failed hotkey registration.
    """
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )

    token_a = _record_and_stop(controller)
    controller.start_recording()
    assert controller._active_request_token == token_a, "precondition"

    controller._on_transcription_failed("provider down", request_token=token_a)

    assert controller._active_request_token is None
    assert token_a not in controller._jobs

    # The new recording produces nothing, so nothing else will ever clear it.
    controller.cancel_current_action()

    assert controller._should_defer_background_insertion() is False
    assert controller._overlay_session_active() is False
    controller.shutdown()
    _ = app


def test_a_background_failure_leaves_a_newer_active_token_alone(monkeypatch, tmp_path):
    """The clear is guarded, and the guard is what makes it safe.

    An older job failing must not clear the token of the newer job that has
    since taken the foreground -- that would hand the overlay away from a live
    transcription and let queued results paste over it.
    """
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="history"
    )

    token_a = _record_and_stop(controller)
    token_b = _record_and_stop(controller)
    assert token_a != token_b
    assert controller._active_request_token == token_b, "precondition"

    controller._on_transcription_failed("provider down", request_token=token_a)

    assert controller._active_request_token == token_b
    controller.shutdown()
    _ = app


# -- Re-paste and the pace; results held only by the pace -------------------


def test_a_re_paste_inside_the_restore_window_waits_for_it(monkeypatch, tmp_path):
    """F10 0.3 s after a paste overwrote the clipboard that paste may still
    be read from, exactly what the pace exists to prevent for every other
    paste. It is held and goes out when the window ends."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 990.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        assert len(_not_inserted_rows(overlay)) == 1
        token_b = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        inserter.fail = set()
        inserter.now = 1000.3

        controller.repaste_last_transcript()

        assert [call[0] for call in inserter.calls] == [
            "transcript A.",
            "transcript B.",
        ]
        assert controller._paste_pace_timer.isActive()
        inserter.now = 1001.5
        controller._on_paste_pace_timeout()

        assert [call[0] for call in inserter.calls][2:] == ["transcript A."]
        assert inserter.paste_times == [1000.0, 1001.5]
        assert _not_inserted_rows(overlay) == []
    finally:
        controller.shutdown()
    _ = app


def test_the_overlay_insert_inside_the_restore_window_waits_for_it(
    monkeypatch, tmp_path
):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        controller._insert_action_text = "offered text."
        inserter.now = 1000.3

        controller.insert_failed_text()

        assert [call[0] for call in inserter.calls] == ["transcript A."]
        inserter.now = 1001.5
        controller._on_paste_pace_timeout()
        assert [call[0] for call in inserter.calls] == [
            "transcript A.",
            "offered text.",
        ]
    finally:
        controller.shutdown()
    _ = app


def test_f10_on_a_result_the_pace_holds_never_pastes_it_twice(monkeypatch, tmp_path):
    """The shown transcript is already on its way; F10 must not send it ahead
    of the pace and then let the timer send it again."""
    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=PacedTextInserter()
    )
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        token_b = _record_and_stop(controller)
        inserter.now = 1000.5
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        inserter.now = 1000.8

        controller.repaste_last_transcript()

        # Every timer that would run, each after its window: a duplicate held
        # behind B's own paste would go out on the second one.
        for now in (1002.5, 1004.5):
            inserter.now = now
            controller._on_paste_pace_timeout()
        assert [call[0] for call in inserter.calls] == [
            "transcript A.",
            "transcript B.",
        ]
        assert controller._pending_repaste is None
    finally:
        controller.shutdown()
    _ = app


def test_a_paced_result_a_recording_then_holds_is_listed_again(monkeypatch, tmp_path):
    """Once a recording defers it, it waits for an unbounded time: the panel
    lists it as "Pending insert" again, as every deferred result."""
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=PacedTextInserter()
    )
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        token_b = _record_and_stop(controller)
        inserter.now = 1000.4
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        assert _queue_labels(overlay) == []

        controller.start_recording()
        inserter.now = 1001.5
        controller._on_paste_pace_timeout()

        assert inserter.calls == [("transcript A.", 321, "auto")]
        assert overlay.queue_updates[-1][0][0] == token_b
        assert "Pending insert" in overlay.queue_updates[-1][0][1]
    finally:
        controller.shutdown()
    _ = app


def test_re_paste_skips_a_possibly_inserted_last_transcript(monkeypatch, tmp_path):
    """A paste whose keystroke may have gone out is never pasted again, also
    not through the last-transcript fallback, and its row stays listed."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.maybe = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_a = _record_and_stop(controller)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        rows = _not_inserted_rows(overlay)
        assert len(rows) == 1 and "Possibly inserted" in rows[0][1]
        inserter.maybe = set()
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert [call[0] for call in inserter.calls] == ["transcript A."]
        assert _not_inserted_rows(overlay) == rows
    finally:
        controller.shutdown()
    _ = app


def test_a_paste_of_the_same_text_leaves_a_possibly_inserted_row_listed(
    monkeypatch, tmp_path
):
    """Only the user's Dismiss takes a possibly-landed row away.

    A later dictation with the same text fails before its keystroke; the
    overlay's Insert on it retires its own row, never the possibly-landed one.
    """
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.maybe = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_a = _record_and_stop(controller)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        possibly = _not_inserted_rows(overlay)
        assert len(possibly) == 1 and "Possibly inserted" in possibly[0][1]
        inserter.maybe = set()
        inserter.fail = {"transcript A."}
        inserter.now += 10.0
        token_b = _record_and_stop(controller)
        controller._on_transcription_ready("transcript A.", request_token=token_b)
        assert len(_not_inserted_rows(overlay)) == 2
        inserter.fail = set()
        inserter.now += 10.0

        controller.insert_failed_text()

        assert [call[0] for call in inserter.calls][-1] == "transcript A."
        assert _not_inserted_rows(overlay) == possibly
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("action", ["clear", "cancel"])
def test_a_result_the_pace_holds_survives_clear_and_cancel(
    monkeypatch, tmp_path, action
):
    """The overlay already shows it as Done; dropping it silently lost a paste
    the user saw finish."""
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=PacedTextInserter()
    )
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        token_b = _record_and_stop(controller)
        inserter.now = 1000.4
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        assert overlay.states[-1] == ("Done", "transcript B.")

        if action == "clear":
            controller.clear_transcription_queue()
        else:
            controller.cancel_queued_transcription(token_b)

        inserter.now = 1001.5
        controller._on_paste_pace_timeout()
        assert inserter.calls[1:] == [("transcript B.", 321, "auto")]
        assert overlay.states[-1] == ("Done", "transcript B.")
    finally:
        controller.shutdown()
    _ = app


def test_a_result_the_pace_holds_is_not_listed_in_the_queue(monkeypatch, tmp_path):
    """Held for at most the restore delay, it flashed the panel open and shut
    as a "Pending insert" row under a "Transcribing 1 recording" title."""
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=PacedTextInserter()
    )
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        token_b = _record_and_stop(controller)
        inserter.now = 1001.0
        updates_before = len(overlay.queue_updates)

        controller._on_transcription_ready("transcript B.", request_token=token_b)
        inserter.now = 1001.5
        controller._on_paste_pace_timeout()

        assert [call[0] for call in inserter.calls] == [
            "transcript A.",
            "transcript B.",
        ]
        assert overlay.queue_updates[updates_before:], "precondition"
        assert all(update == [] for update in overlay.queue_updates[updates_before:]), (
            overlay.queue_updates[updates_before:]
        )
    finally:
        controller.shutdown()
    _ = app


# -- Re-paste during an open batch capture (owner's decision, 2026-10-01) ----


def test_a_re_paste_during_a_batch_recording_inserts_the_waiting_rows(
    monkeypatch, tmp_path
):
    """The paste goes to the current focus; the recording keeps its own
    target snapshot and its overlay session, and the microphone stays open."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_a = _record_and_stop(controller)
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        assert len(_not_inserted_rows(overlay)) == 1
        controller.start_recording()
        assert controller._audio_capture is not None, "precondition"
        snapshot = (
            controller._target_window_handle,
            controller._target_focus_signature,
        )
        # The user has clicked into another window since the recording began.
        focus.current, focus.current_focus, focus.current_caret = 555, 556, 557
        states_before = list(overlay.states)
        inserter.fail = set()
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert inserter.calls[1:] == [("transcript A.", 557, "auto")]
        assert _not_inserted_rows(overlay) == []
        assert (
            controller._target_window_handle,
            controller._target_focus_signature,
        ) == snapshot
        assert overlay.states == states_before
        assert controller._audio_capture is not None
    finally:
        controller.shutdown()
    _ = app


def test_a_re_paste_during_a_batch_recording_waits_for_the_pace(monkeypatch, tmp_path):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"transcript A."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 990.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        token_b = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        controller.start_recording()
        inserter.fail = set()
        inserter.now = 1000.3

        controller.repaste_last_transcript()

        assert [call[0] for call in inserter.calls][2:] == []
        inserter.now = 1001.5
        controller._on_paste_pace_timeout()
        assert [call[0] for call in inserter.calls][2:] == ["transcript A."]
        assert _not_inserted_rows(overlay) == []
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("user_moves_again", [False, True])
def test_a_queued_paste_cannot_choose_the_target_of_a_held_f10(
    monkeypatch, tmp_path, user_moves_again
):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"recover this"}
    controller, _app, _overlay, inserter, focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        failed = _record_and_stop(controller)
        controller._on_transcription_ready("recover this", request_token=failed)
        inserter.fail.clear()
        first = _record_and_stop(controller)
        controller._on_transcription_ready("first batch", request_token=first)
        queued = _record_and_stop(controller)
        controller._on_transcription_ready("queued batch", request_token=queued)

        focus.captured, focus.captured_focus, focus.captured_caret = 111, 222, 333
        focus.current, focus.current_focus, focus.current_caret = 111, 222, 333
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == ["recover this", "first batch"]

        inserter.now += CLIPBOARD_RESTORE_DELAY_S
        controller._on_paste_pace_timeout()
        assert inserter.calls[-1] == ("queued batch", 321, "auto")
        assert focus.current == 987
        if user_moves_again:
            focus.current, focus.current_focus, focus.current_caret = 555, 556, 557

        inserter.now += CLIPBOARD_RESTORE_DELAY_S
        controller._on_paste_pace_timeout()
        assert inserter.calls[2:] == [
            ("queued batch", 321, "auto"),
            ("recover this", 557 if user_moves_again else 333, "auto"),
        ]
    finally:
        controller.shutdown()


def test_a_clipboard_restore_that_failed_for_good_reaches_the_tray(
    monkeypatch, tmp_path
):
    """The inserter reports on its restore's timer thread; the controller
    hands that to a signal, which main.py shows in the tray."""

    class ReportingInserter(PacedTextInserter):
        def __init__(self):
            super().__init__()
            self.restore_failure_handler = None

        def set_restore_failure_handler(self, handler):
            self.restore_failure_handler = handler

    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=ReportingInserter()
    )
    reported: list[tuple[str, bool]] = []
    controller.clipboard_restore_failed.connect(
        lambda message: reported.append(
            (message, QtCore.QThread.currentThread() is app.thread())
        )
    )
    try:
        assert callable(inserter.restore_failure_handler)

        # Called from the restore's timer thread, as the inserter does.
        worker = threading.Thread(
            target=inserter.restore_failure_handler,
            args=("Your clipboard could not be put back.",),
        )
        worker.start()
        worker.join(timeout=5)
        deadline = time.monotonic() + 5
        while not reported and time.monotonic() < deadline:
            app.processEvents()

        # Delivered on the Qt thread, where the tray may be touched.
        assert reported == [("Your clipboard could not be put back.", True)]
    finally:
        controller.shutdown()
    _ = app


# -- Rows and held results are identified by identity, never by text --------


def test_the_overlay_insert_retires_only_its_own_row(monkeypatch, tmp_path):
    """Two dictations "okay." both fail: two rows. Insert pastes the one the
    offer is about, and the other dictation is still not inserted."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"okay."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_1 = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token_1)
        token_2 = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token_2)
        rows = _not_inserted_rows(overlay)
        assert len(rows) == 2
        inserter.fail = set()
        inserter.now += 10.0

        controller.insert_failed_text()

        assert [call[0] for call in inserter.calls] == ["okay.", "okay.", "okay."]
        # The offer is the newest failure's: its row goes, the older stays.
        assert _not_inserted_rows(overlay) == [rows[0]]
    finally:
        controller.shutdown()
    _ = app


def test_insert_on_an_offer_a_failed_repaste_painted_retires_its_row(
    monkeypatch, tmp_path
):
    """F10 re-pastes the listed row and fails before its keystroke; the offer
    it paints used to carry no row, so its successful Insert left the row
    listed and the next F10 pasted the same text a second time."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"okay."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token)
        assert len(_not_inserted_rows(overlay)) == 1
        inserter.now += 10.0
        controller.repaste_last_transcript()
        assert overlay.states[-1][0] == "Error"
        inserter.fail = set()
        inserter.now += 10.0

        controller.insert_failed_text()

        assert _not_inserted_rows(overlay) == []
        inserter.now += 10.0
        token_next = _record_and_stop(controller)
        controller._on_transcription_ready("next.", request_token=token_next)
        inserter.now += 10.0
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [
            "okay.",
            "okay.",
            "okay.",
            "next.",
            "next.",
        ]
    finally:
        controller.shutdown()
    _ = app


def test_insert_on_an_offer_a_failed_insert_painted_retires_its_row(
    monkeypatch, tmp_path
):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"okay."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token)
        inserter.now += 10.0
        controller.insert_failed_text()  # fails before its keystroke again
        assert overlay.states[-1][0] == "Error"
        assert len(_not_inserted_rows(overlay)) == 1
        inserter.fail = set()
        inserter.now += 10.0

        controller.insert_failed_text()

        assert _not_inserted_rows(overlay) == []
    finally:
        controller.shutdown()
    _ = app


def test_insert_on_a_failed_repaste_of_several_rows_retires_all_of_them(
    monkeypatch, tmp_path
):
    """A re-paste of two waiting rows is one joined text; its offer covers
    both rows, and its Insert retires both."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"first.", "second."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_1 = _record_and_stop(controller)
        controller._on_transcription_ready("first.", request_token=token_1)
        inserter.now += 10.0
        token_2 = _record_and_stop(controller)
        controller._on_transcription_ready("second.", request_token=token_2)
        assert len(_not_inserted_rows(overlay)) == 2
        inserter.now += 10.0
        controller.repaste_last_transcript()  # both rows, joined: fails
        assert overlay.states[-1][0] == "Error"
        inserter.fail = set()
        inserter.now += 10.0

        controller.insert_failed_text()

        assert _not_inserted_rows(overlay) == []
        assert "first." in inserter.calls[-1][0]
        assert "second." in inserter.calls[-1][0]
    finally:
        controller.shutdown()
    _ = app


def test_f10_pastes_the_shown_transcript_when_another_dictation_may_have_landed(
    monkeypatch, tmp_path
):
    """An older dictation "okay." may have landed and is listed so. A newer
    "okay." was inserted fine; F10 re-pastes the newer one -- a different
    dictation, which the text match refused."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.maybe = {"okay."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_1 = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token_1)
        assert "Possibly inserted" in _not_inserted_rows(overlay)[0][1]
        inserter.maybe = set()
        inserter.now += 10.0
        token_2 = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token_2)
        assert overlay.states[-1] == ("Done", "okay.")
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert [call[0] for call in inserter.calls] == ["okay.", "okay.", "okay."]
    finally:
        controller.shutdown()
    _ = app


def test_f10_refuses_the_shown_transcript_whose_own_paste_may_have_landed(
    monkeypatch, tmp_path
):
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.maybe = {"okay."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token)
        inserter.maybe = set()
        inserter.now += 10.0

        controller.repaste_last_transcript()

        assert [call[0] for call in inserter.calls] == ["okay."]
        assert "may already have been inserted" in overlay.states[-1][1]
    finally:
        controller.shutdown()
    _ = app


def test_a_paced_insert_still_retires_its_row(monkeypatch, tmp_path):
    """The overlay's Insert inside the previous paste's restore window is held
    and run by the pace timer; it carries the offer's rows through the wait."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"okay."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token = _record_and_stop(controller)
        controller._on_transcription_ready("okay.", request_token=token)
        assert len(_not_inserted_rows(overlay)) == 1
        inserter.fail = set()
        # Another paste's keystroke just went out: the Insert waits for it.
        inserter.last_keystroke_at = inserter.now

        controller.insert_failed_text()

        assert [call[0] for call in inserter.calls] == ["okay."]
        inserter.now += 10.0
        controller._on_paste_pace_timeout()
        assert [call[0] for call in inserter.calls] == ["okay.", "okay."]
        assert _not_inserted_rows(overlay) == []
    finally:
        controller.shutdown()
    _ = app


def test_f10_pastes_a_row_whose_text_a_held_result_shares(monkeypatch, tmp_path):
    """A listed row "okay." and a pace-held foreground result "okay." are two
    dictations: F10 inserts the row after the held one, both go in."""
    _fake_clipboard(monkeypatch)
    inserter = SelectiveTextInserter()
    inserter.fail = {"okay."}
    controller, app, overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=inserter
    )
    try:
        token_1 = _record_and_stop(controller)
        inserter.now = 990.0
        controller._on_transcription_ready("okay.", request_token=token_1)
        assert len(_not_inserted_rows(overlay)) == 1
        inserter.fail = set()
        token_2 = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("first.", request_token=token_2)
        token_3 = _record_and_stop(controller)
        inserter.now = 1000.4
        controller._on_transcription_ready("okay.", request_token=token_3)
        inserter.now = 1000.5

        controller.repaste_last_transcript()

        for now in (1001.7, 1003.5):
            inserter.now = now
            controller._on_paste_pace_timeout()
        assert [call[0] for call in inserter.calls] == [
            "okay.",
            "first.",
            "okay.",
            "okay.",
        ]
        assert _not_inserted_rows(overlay) == []
    finally:
        controller.shutdown()
    _ = app


def test_f10_on_a_held_shown_transcript_says_so_in_the_tray(monkeypatch, tmp_path):
    """Skipped for a real reason -- it is about to be pasted -- and told."""
    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", inserter=PacedTextInserter()
    )
    busy: list[str] = []
    controller.busy_overlay_error.connect(busy.append)
    try:
        token_a = _record_and_stop(controller)
        inserter.now = 1000.0
        controller._on_transcription_ready("transcript A.", request_token=token_a)
        token_b = _record_and_stop(controller)
        inserter.now = 1000.5
        controller._on_transcription_ready("transcript B.", request_token=token_b)
        inserter.now = 1000.8

        controller.repaste_last_transcript()

        assert len(busy) == 1 and "about to be inserted" in busy[0], busy
        assert controller._pending_repaste is None
    finally:
        controller.shutdown()
    _ = app


class _LanguageRecordingTranscriber:
    """A cached-runtime stand-in that answers with the language it was set to."""

    instances: list = []

    def __init__(self, settings):
        self.language_mode = settings.language_mode
        self.seen_languages: list[str] = []
        type(self).instances.append(self)

    def set_language_mode(self, mode):
        self.language_mode = mode

    def transcribe_batch(self, _audio):
        self.seen_languages.append(self.language_mode)
        return f"text in {self.language_mode}"

    def close(self):
        pass


def test_each_queued_recording_is_transcribed_in_the_language_it_was_recorded_in(
    monkeypatch, tmp_path
):
    """Recording 1 in English, then German: both wait, each keeps its own."""
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    _LanguageRecordingTranscriber.instances = []
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda settings, **_kw: _LanguageRecordingTranscriber(settings),
    )

    token_a = _record_and_stop(controller)
    controller.set_language_mode("de")
    token_b = _record_and_stop(controller)
    controller.set_language_mode("fr")

    assert controller._jobs[token_a].settings.language_mode == "en"
    assert controller._jobs[token_b].settings.language_mode == "de"

    for fn, args, _kwargs in list(controller._executor.calls):
        fn(*args)
    app.processEvents()

    assert len(_LanguageRecordingTranscriber.instances) == 1
    assert _LanguageRecordingTranscriber.instances[0].seen_languages == ["en", "de"]
    assert [e.text for e in history.load()] == ["text in en", "text in de"]
    controller.shutdown()


@pytest.mark.parametrize(
    ("model_size", "keep_loaded", "runtimes"),
    [
        # A cached runtime serves both jobs; the language is applied per job.
        ("small", False, 1),
        # The Cohere Node runtime is built per job unless it is kept loaded.
        ("cohere-transcribe-03-2026", False, 2),
        ("cohere-transcribe-03-2026", True, 1),
    ],
)
def test_a_language_switch_never_changes_or_reloads_queued_work(
    monkeypatch, tmp_path, model_size, keep_loaded, runtimes
):
    """The switch lands while job 1 runs: it keeps English, job 2 gets German."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    controller._settings = replace(
        controller.settings, model_size=model_size, keep_onnx_model_loaded=keep_loaded
    )
    _LanguageRecordingTranscriber.instances = []
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda settings, **_kw: _LanguageRecordingTranscriber(settings),
    )
    token_a = _record_and_stop(controller)
    controller.set_language_mode("de")
    token_b = _record_and_stop(controller)

    first_run = _LanguageRecordingTranscriber.transcribe_batch

    def switch_while_running(self, audio):
        # The user picks another language in the overlay while this job runs.
        controller.set_language_mode("fr")
        return first_run(self, audio)

    monkeypatch.setattr(
        _LanguageRecordingTranscriber, "transcribe_batch", switch_while_running
    )
    (fn_a, args_a, _), (fn_b, args_b, _) = controller._executor.calls
    fn_a(*args_a)
    monkeypatch.setattr(_LanguageRecordingTranscriber, "transcribe_batch", first_run)
    fn_b(*args_b)
    app.processEvents()

    seen = [
        language
        for runtime in _LanguageRecordingTranscriber.instances
        for language in runtime.seen_languages
    ]
    assert seen == ["en", "de"]
    assert len(_LanguageRecordingTranscriber.instances) == runtimes
    assert not controller._pending_transcriber_cache_reset
    assert token_a not in controller._jobs
    assert token_b not in controller._jobs
    controller.shutdown()


class _LanguageNotingStream(FakeStreamingTranscriber):
    """A live stream that notes every language it is set to."""

    def __init__(self, settings):
        super().__init__()
        self.language_mode = settings.language_mode
        self.language_sets: list[str] = []

    def set_language_mode(self, mode):
        self.language_mode = mode
        self.language_sets.append(mode)


@pytest.mark.parametrize("settings_mode", ["batch", "streaming"])
def test_a_language_pick_during_a_recording_applies_to_the_next_one(
    monkeypatch, tmp_path, settings_mode
):
    """The overlay's Lang button is enabled while Listening (2026-10-23): a
    pick then must not reach the recording in progress -- its job keeps the
    language it started under and a live stream is never told about the pick
    -- and the next recording starts under the new one."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    runtimes: list[_LanguageNotingStream] = []

    def make(settings, **_kw):
        runtimes.append(_LanguageNotingStream(settings))
        return runtimes[-1]

    monkeypatch.setattr("stt_app.controller.create_transcriber", make)
    controller._settings = replace(controller._settings, mode=settings_mode)

    controller.start_recording()
    controller.set_language_mode("de")
    controller.stop_recording()
    first = controller._active_request_token

    assert controller._jobs[first].settings.language_mode == "en"
    assert controller.settings.language_mode == "de"
    for runtime in runtimes:
        assert "de" not in runtime.language_sets, "the live runtime was retargeted"
    if settings_mode == "streaming":
        controller._on_transcription_ready("first", request_token=first)

    second = _record_and_stop(controller)

    assert controller._jobs[second].settings.language_mode == "de"
    controller.shutdown()
    _ = app


def test_retry_uses_the_language_the_recording_was_made_in(monkeypatch, tmp_path):
    """Owner decision 2026-10-17 (it was "the language selected now" before):
    a retry transcribes the recording in the language it was made in. Engine
    and model stay the current ones -- a user switches provider after a
    provider failure -- and the language selection itself is not touched."""
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    token = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token)
    controller.set_language_mode("de")
    controller._settings = replace(controller._settings, engine="groq")

    assert controller.retry_last_transcription() is True

    retry_job = controller._jobs[controller._active_request_token]
    assert retry_job.settings.language_mode == "en"
    assert retry_job.engine == "groq"
    assert controller.settings.language_mode == "de"
    assert overlay.states[-1][0] == "Processing"
    assert "English" in overlay.states[-1][1], overlay.states[-1]
    controller.shutdown()
    _ = app


def test_a_streaming_dictations_retry_uses_its_language_too(monkeypatch, tmp_path):
    """A streaming recording is retried as a batch job; the language is the one
    its stream was started with."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    controller._settings = replace(controller._settings, mode="streaming")
    token = _record_and_stop(controller)
    assert controller._jobs[token].mode == "streaming"
    controller._on_transcription_failed("boom", request_token=token)
    controller.set_language_mode("de")

    assert controller.retry_last_transcription() is True

    retry_job = controller._jobs[controller._active_request_token]
    assert retry_job.mode == "batch"
    assert retry_job.settings.language_mode == "en"
    controller.shutdown()
    _ = app


def test_a_dying_streams_recording_is_retried_in_its_language(monkeypatch, tmp_path):
    """The stream's runtime fails while the microphone is open: the road that
    keeps the audio for Retry has no job, only the session's own settings."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    controller._settings = replace(controller._settings, mode="streaming")
    controller.start_recording()
    assert controller._streaming_recording is True
    controller.set_language_mode("de")
    assert controller.settings.language_mode == "de"

    controller._on_transcription_failed("socket closed")
    assert controller.retry_last_transcription() is True

    retry_job = controller._jobs[controller._active_request_token]
    assert retry_job.settings.language_mode == "en"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        # Cohere never offers Auto: the recorded Auto is not sent, the
        # selected German is.
        pytest.param("auto", "de", id="recorded language not offered"),
        pytest.param("en", "en", id="recorded language offered"),
    ],
)
def test_retry_keeps_the_recorded_language_only_where_the_engine_offers_it(
    monkeypatch, tmp_path, caplog, recorded, expected
):
    """The engine the user retries with may not offer the language the audio
    was recorded in. Passed on, a provider's own normalization picks a
    stand-in (for Cohere German); the
    language selected now is one the user picked for that engine."""
    caplog.set_level(logging.INFO)
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode=recorded
    )
    token = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token)
    controller._settings = replace(
        controller._settings, model_size="cohere-transcribe-03-2026", language_mode="de"
    )

    assert controller.retry_last_transcription() is True

    retry_job = controller._jobs[controller._active_request_token]
    assert retry_job.settings.language_mode == expected
    detail = overlay.states[-1][1]
    if expected == recorded:
        assert "retry_recorded_language_not_offered" not in caplog.text
        assert "do not offer" not in detail
    else:
        assert "retry_recorded_language_not_offered" in caplog.text
        assert "do not offer the recorded language (Auto)" in detail
        assert "selected language (German)" in detail
    controller.shutdown()
    _ = app


def test_retry_names_the_language_that_runs_when_the_selection_is_not_offered_either(
    monkeypatch, tmp_path
):
    """A saved selection the engine does not offer stays saved: the overlay
    shows the first language of the engine's list and the provider's own
    normalization runs that one, while the settings still say the stale one. A
    retry that names the "selected" language then says Afrikaans for a request
    that ran in Auto. The language that is sent is the one that is named."""
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="af"
    )
    token = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token)
    # Fun-ASR offers neither the recorded Afrikaans nor the saved one.
    controller._settings = replace(controller._settings, engine="funasr")
    assert controller._settings.language_mode == "af"

    assert controller.retry_last_transcription() is True

    retry_job = controller._jobs[controller._active_request_token]
    assert retry_job.settings.language_mode == "auto"
    detail = overlay.states[-1][1]
    assert "do not offer the recorded language (Afrikaans)" in detail
    assert "the selected language (Afrikaans) is not offered either" in detail
    assert "using Auto" in detail
    assert controller._settings.language_mode == "af", "the saved selection is kept"
    controller.shutdown()
    _ = app


def _a_retry_under_cohere_that_finished(
    monkeypatch,
    tmp_path,
    *,
    recorded,
    text="hallo",
    newer_dictation=False,
    on_notice=None,
    before_delivery=None,
):
    """A dictation recorded in `recorded` failed; the engine is switched to
    Cohere (no Auto, German selected) and the Retry delivers `text`, as a
    background result when `newer_dictation` took the overlay first. Returns
    the controller, the app, the tray messages, the history store, the failed
    recording's audio and the recordings folder (a setting, so that nothing
    is written outside the test's folder). `on_notice` is called with each
    tray message, to look at the state it arrives in; `before_delivery` with
    the controller and the history store, just before the result arrives."""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        language_mode=recorded,
        recordings_dir=str(recordings),
    )
    token = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token)
    audio = controller._last_failed_wav_bytes
    controller._settings = replace(
        controller._settings, model_size="cohere-transcribe-03-2026", language_mode="de"
    )
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    if on_notice is not None:
        controller.busy_overlay_error.connect(on_notice)
    assert controller.retry_last_transcription() is True
    retry_token = controller._active_request_token
    if newer_dictation:
        assert _record_and_stop(controller) != retry_token
    if before_delivery is not None:
        before_delivery(controller, history)
    controller._on_transcription_ready(text, request_token=retry_token)
    return controller, app, tray, history, audio, recordings


def test_a_fallback_retry_keeps_its_audio_in_the_recordings_folder_and_links_it(
    monkeypatch, tmp_path
):
    """The recorded language was not offered, so the transcript is in another
    language than the speech. Nothing of that survived the first progress
    line, and the managed recording is one slot: it is deleted by the next
    start (its transcript is in History) and replaced by the next dictation.
    The audio is therefore kept in the recordings folder as a kept copy
    ("Keep Recordings" counts it), and the History entry links it:
    Retranscribe takes a language there. The managed slot completes as for
    any success."""
    controller, app, tray, history, audio, recordings = (
        _a_retry_under_cohere_that_finished(monkeypatch, tmp_path, recorded="auto")
    )

    [entry] = history.load()
    kept = Path(entry.source_audio_path)
    assert kept.parent == recordings
    assert kept.read_bytes() == audio
    assert not ARCHIVED_RECORDING_NAME_RE.fullmatch(kept.name), "a count prunes it"
    assert resolve_history_audio_path(entry) == kept
    assert controller._last_recording_store.load() is None, "completed as usual"
    assert tray == [
        (
            "The retry ran in German because Auto is not offered by the current "
            "engine and model. The audio is kept: Retranscribe... in History runs "
            "it in another language."
        )
    ]
    controller.shutdown()
    _ = app


_FALLBACK_NOTICE = (
    "The retry ran in German because Auto is not offered by the current "
    "engine and model. "
)


@pytest.mark.parametrize("newer_dictation", [False, True])
def test_the_fallback_notice_comes_after_the_history_entry(
    monkeypatch, tmp_path, newer_dictation
):
    """The notice points to Retranscribe in History, so it is sent once the
    entry exists, on the foreground road and on the background one (a newer
    dictation holds the overlay)."""
    entries_when_told: list[int] = []
    # The helper delivers before it returns, so the store it makes is not
    # bound yet when the notice arrives: read the same file.
    history_file = TranscriptHistoryStore(tmp_path / "history.json")
    controller, app, tray, history, audio, _recordings = (
        _a_retry_under_cohere_that_finished(
            monkeypatch,
            tmp_path,
            recorded="auto",
            newer_dictation=newer_dictation,
            on_notice=lambda _message: entries_when_told.append(
                len(history_file.load())
            ),
        )
    )

    assert entries_when_told == [1]
    assert tray == [
        _FALLBACK_NOTICE
        + "The audio is kept: Retranscribe... in History runs it in another language."
    ]
    [entry] = history.load()
    assert Path(entry.source_audio_path).read_bytes() == audio
    controller.shutdown()
    _ = app


def _refuse_the_history_write_and_perhaps_the_move(monkeypatch, *, move_fails):
    """A `before_delivery` hook: History refuses the entry (a read-only file),
    and with `move_fails` the move of the copy to the recordings folder fails
    too, which leaves the copy in the unfinished recordings folder."""

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    def _hook(controller, history):
        monkeypatch.setattr(history, "add_entry", _refuse)
        if move_fails:
            monkeypatch.setattr(
                controller._unfinished_recording_store, "move_to", _refuse
            )

    return _hook


def _files_kept_anywhere(controller, recordings):
    """Every file in the recordings folder and the unfinished recordings
    folder."""
    return [
        path
        for folder in (recordings, controller._unfinished_recording_store.directory)
        if folder.exists()
        for path in folder.iterdir()
    ]


@pytest.mark.parametrize("move_fails", [False, True], ids=["moved", "move-failed"])
def test_a_refused_history_write_leaves_a_fallback_retrys_audio_to_the_managed_recording(
    monkeypatch, tmp_path, move_fails
):
    """The History write failed, so no entry links the copy and nothing in the
    app leads to it; no recordings count prunes it either, so it would stay as
    a file nobody knows about. The retry is of the recording the managed slot
    still holds, so the slot keeps the audio (marked failed) and the copy is
    deleted, from whichever folder it sits in. The notice says the transcript
    was not saved and that the last recording is what is kept."""
    controller, app, tray, history, _audio, recordings = (
        _a_retry_under_cohere_that_finished(
            monkeypatch,
            tmp_path,
            recorded="auto",
            before_delivery=_refuse_the_history_write_and_perhaps_the_move(
                monkeypatch, move_fails=move_fails
            ),
        )
    )

    assert history.load() == []
    # The copy left; the recording is secured in the unfinished folder
    # because its transcript is in no History entry (2026-11-25), so the next
    # recording overwriting the slot cannot lose it.
    [secured] = _files_kept_anywhere(controller, recordings)
    assert secured.parent == controller._unfinished_recording_store.directory
    assert tray == [
        _FALLBACK_NOTICE
        + "The transcript could not be saved to History (see the log); the last "
        "recording is kept only until the next dictation or restart."
    ]
    store = controller._last_recording_store
    state = store.load()
    assert state is not None and state.status == "failed"
    assert store.selectable_path() is not None
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("move_fails", [False, True], ids=["moved", "move-failed"])
def test_a_refused_history_write_keeps_a_fallback_retrys_copy_the_slot_cannot_hold(
    monkeypatch, tmp_path, caplog, move_fails
):
    """The retry finished behind a newer dictation, whose recording replaced the
    retried one in the managed slot, and History refused the entry: the copy is
    the only audio left, so it stays -- in the unfinished recordings folder,
    moved there or back there, because its transcript is in no History entry
    and the next start must offer it (2026-11-25) -- and the log names the
    file. The newer dictation's recording is not relabeled."""
    caplog.set_level(logging.WARNING)
    controller, app, tray, history, audio, recordings = (
        _a_retry_under_cohere_that_finished(
            monkeypatch,
            tmp_path,
            recorded="auto",
            newer_dictation=True,
            before_delivery=_refuse_the_history_write_and_perhaps_the_move(
                monkeypatch, move_fails=move_fails
            ),
        )
    )

    assert history.load() == []
    [kept] = _files_kept_anywhere(controller, recordings)
    assert kept.parent == controller._unfinished_recording_store.directory
    assert kept.name.startswith("unfinished_")
    assert kept.read_bytes() == audio
    assert str(kept) in caplog.text, "the log names the only copy of the audio"
    assert tray == [
        _FALLBACK_NOTICE
        + "The audio is kept in the unfinished recordings folder, but its "
        "transcript could not be saved to History (see the log)."
    ]
    newer = controller._jobs[controller._active_request_token]
    state = controller._last_recording_store.load()
    assert state is not None and state.recording_id == newer.source_recording_id
    assert state.status != "failed", "the newer recording is not relabeled"
    controller.shutdown()
    _ = app


def test_a_refused_history_write_and_a_refused_copy_keep_the_secured_audio(
    monkeypatch, tmp_path
):
    """The retry finished behind a newer dictation, a fresh copy could not be
    written and History refused the entry too. Until 2026-11-24 no audio of
    the retry was kept anywhere; now the newer dictation's stop wrote the
    retry's recording to the unfinished store before it took the slot (D4),
    and the delivery takes that copy over; History refused the entry, so it
    stays an unfinished recording the next start offers, and the notice says
    where it is instead of saying it is lost."""

    def _refuse(*_args, **_kwargs):
        raise OSError("disk full")

    def _hook(controller, history):
        monkeypatch.setattr(history, "add_entry", _refuse)
        monkeypatch.setattr(controller._unfinished_recording_store, "save", _refuse)

    controller, app, tray, history, audio, recordings = (
        _a_retry_under_cohere_that_finished(
            monkeypatch,
            tmp_path,
            recorded="auto",
            newer_dictation=True,
            before_delivery=_hook,
        )
    )

    assert history.load() == []
    [kept] = _files_kept_anywhere(controller, recordings)
    assert kept.parent == controller._unfinished_recording_store.directory
    assert kept.read_bytes() == audio
    assert tray == [
        _FALLBACK_NOTICE
        + "The audio is kept in the unfinished recordings folder, but its "
        "transcript could not be saved to History (see the log)."
    ]
    controller.shutdown()
    _ = app


def test_the_kept_audio_survives_the_next_start_and_the_next_dictation(
    monkeypatch, tmp_path
):
    """Both ways the managed slot's copy was lost: the next start finds the
    failed recording recoverable with its transcript already in History and
    completes it (deleting the WAV), and the next dictation replaces it."""
    controller, app, _tray, history, audio, _recordings = (
        _a_retry_under_cohere_that_finished(monkeypatch, tmp_path, recorded="auto")
    )
    [entry] = history.load()
    kept = Path(entry.source_audio_path)
    assert kept.is_file(), "the entry links a copy that exists"
    store = controller._last_recording_store

    shown = main_module._offer_unfinished_recordings(
        last_recording_store=store,
        history_store=history,
        unfinished_store=controller._unfinished_recording_store,
        transcribe=lambda _recording, _progress: (True, "text"),
        keep_dir=tmp_path / "keep",
    )
    assert shown is None, "nothing is offered a second time"
    assert resolve_history_audio_path(entry, store) == kept

    _record_and_stop(controller)

    assert kept.read_bytes() == audio
    assert resolve_history_audio_path(entry, store) == kept
    controller.shutdown()
    _ = app


def test_a_retry_in_the_recorded_language_keeps_no_extra_copy(monkeypatch, tmp_path):
    """Negative control: English is offered by Cohere, so nothing fell back.
    Retention settings decide as before: no copy, no link, no notice, and the
    managed recording is completed (deleted unless kept)."""
    controller, app, tray, history, _audio, recordings = (
        _a_retry_under_cohere_that_finished(monkeypatch, tmp_path, recorded="en")
    )

    [entry] = history.load()
    assert entry.source_audio_path == ""
    assert not recordings.exists()
    assert tray == []
    store = controller._last_recording_store
    assert store.load() is None and store.selectable_path() is None
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "failure",
    [OSError("disk full"), RuntimeError("unexpected")],
    ids=["oserror", "runtimeerror"],
)
def test_a_fallback_retry_says_so_when_its_audio_could_not_be_kept(
    monkeypatch, tmp_path, failure
):
    """The notice promises nothing the disk refused, and nothing a bug in the
    copy can take from the transcript: whatever the copy raises, the delivery
    goes on without it, History gets the entry, and the managed recording is
    kept (marked failed) rather than completed -- completing it deleted the
    only audio left. The line names the language and says what is kept."""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        language_mode="auto",
        recordings_dir=str(recordings),
    )
    token = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token)
    controller._settings = replace(
        controller._settings, model_size="cohere-transcribe-03-2026", language_mode="de"
    )

    def _refuse(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(controller._unfinished_recording_store, "save", _refuse)
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    assert controller.retry_last_transcription() is True

    controller._on_transcription_ready(
        "hallo", request_token=controller._active_request_token
    )

    [entry] = history.load()
    assert entry.text == "hallo" and entry.source_audio_path == ""
    assert tray == [
        _FALLBACK_NOTICE
        + "The audio could not be copied (see the log); the last recording is "
        "kept only until the next dictation or restart."
    ]
    store = controller._last_recording_store
    state = store.load()
    assert state is not None and state.status == "failed"
    assert store.selectable_path() is not None
    controller.shutdown()
    _ = app


def test_the_no_copy_notice_does_not_promise_a_recording_a_newer_dictation_replaced(
    monkeypatch, tmp_path
):
    """The fallback retry of R finishes behind a newer dictation D2 (the
    background road) and its copy fails. The managed slot holds D2's recording
    by then, so marking R failed changes nothing, and the delivery retires the
    retry's own bytes of R: no audio of R is kept anywhere, and the notice must
    not say that "the last recording" is -- that is D2's, and it is not
    relabeled either. The whole unfinished store fails here (`find` too):
    with a working `find` the copy the newer dictation's stop secured would be
    taken over instead (2026-11-24, D4)."""

    def _refuse(*_args, **_kwargs):
        raise OSError("disk full")

    def _hook(controller, _history):
        monkeypatch.setattr(controller._unfinished_recording_store, "save", _refuse)
        monkeypatch.setattr(controller._unfinished_recording_store, "find", _refuse)

    controller, app, tray, history, _audio, _recordings = (
        _a_retry_under_cohere_that_finished(
            monkeypatch,
            tmp_path,
            recorded="auto",
            newer_dictation=True,
            before_delivery=_hook,
        )
    )

    [entry] = history.load()
    assert entry.text == "hallo" and entry.source_audio_path == ""
    assert controller._last_failed_wav_bytes == b"", "the retry slot is retired"
    assert tray == [_FALLBACK_NOTICE + "The audio could not be kept (see the log)."]
    newer = controller._jobs[controller._active_request_token]
    state = controller._last_recording_store.load()
    assert state is not None and state.recording_id == newer.source_recording_id
    assert state.status != "failed", "the newer recording is not relabeled"
    controller.shutdown()
    _ = app


def test_a_saved_copy_that_cannot_be_found_again_is_logged(
    monkeypatch, tmp_path, caplog
):
    """The scan returns no rows although the file was just written.
    Nothing is linked, and the log says a file may sit in
    the unfinished folder."""
    caplog.set_level(logging.WARNING)
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", recordings_dir=str(recordings)
    )
    monkeypatch.setattr(
        controller._unfinished_recording_store,
        "find_all",
        lambda _recording_id, **_kwargs: [],
    )
    token = _record_and_stop(controller)

    controller._on_transcription_ready(_GAP_TEXT, request_token=token)

    [entry] = history.load()
    assert entry.source_audio_path == ""
    assert "could not be found again" in caplog.text
    assert list(controller._unfinished_recording_store.directory.iterdir())
    controller.shutdown()
    _ = app


_GAP_TEXT = "erster teil [no text returned for 0:16-0:31] dritter teil"


def _a_dictation_whose_transcript_has_a_gap(
    monkeypatch, tmp_path, *, before_delivery=None, **overrides
):
    """A dictation is recorded and its remote transcript comes back with a gap
    marker (a part that held sound returned no text). Returns the controller,
    the app, the history store, the recorded audio and the recordings folder (a
    setting, so that nothing is written outside the test's folder).
    `before_delivery` is called with the controller and the history store just
    before the result arrives."""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        recordings_dir=str(recordings),
        **overrides,
    )
    token = _record_and_stop(controller)
    audio = controller._request_audio_by_token[token][0]
    if before_delivery is not None:
        before_delivery(controller, history)
    controller._on_transcription_ready(_GAP_TEXT, request_token=token)
    return controller, app, history, audio, recordings


def test_a_gap_transcript_keeps_its_audio_in_the_recordings_folder_and_links_it(
    monkeypatch, tmp_path
):
    """The marker tells the user to listen to the stretch it names. The only
    copy of the audio was the managed last recording, kept by marking it
    failed: one slot, replaced by the next dictation. The audio now goes where
    retained audio goes, the recordings folder, as a kept copy (`kept_*`),
    and the History entry links it (Retranscribe); the managed slot completes
    as for any success."""
    controller, app, history, audio, recordings = (
        _a_dictation_whose_transcript_has_a_gap(monkeypatch, tmp_path)
    )

    [entry] = history.load()
    assert entry.text == _GAP_TEXT
    kept = Path(entry.source_audio_path)
    assert kept.parent == recordings
    assert kept.read_bytes() == audio
    assert not ARCHIVED_RECORDING_NAME_RE.fullmatch(kept.name), "a count prunes it"
    assert resolve_history_audio_path(entry) == kept
    assert controller._last_recording_store.load() is None, "completed as usual"
    controller.shutdown()
    _ = app


def test_the_gap_audio_survives_the_next_dictation_and_the_next_start(
    monkeypatch, tmp_path
):
    """The hole: the next dictation replaces the managed recording, which was
    the only audio of the gap. The next start neither offers the recording a
    second time nor touches the copy."""
    controller, app, history, audio, _recordings = (
        _a_dictation_whose_transcript_has_a_gap(monkeypatch, tmp_path)
    )
    [entry] = history.load()
    kept = Path(entry.source_audio_path)
    store = controller._last_recording_store

    shown = main_module._offer_unfinished_recordings(
        last_recording_store=store,
        history_store=history,
        unfinished_store=controller._unfinished_recording_store,
        transcribe=lambda _recording, _progress: (True, "text"),
        keep_dir=tmp_path / "keep",
    )
    assert shown is None, "nothing is offered a second time"
    assert kept.read_bytes() == audio

    _record_and_stop(controller)

    assert kept.read_bytes() == audio
    assert resolve_history_audio_path(entry, store) == kept
    controller.shutdown()
    _ = app


def test_a_background_gap_transcript_keeps_its_audio_too(monkeypatch, tmp_path):
    """The older dictation finishes behind a newer one (the background road):
    the newer recording has replaced the managed slot by then."""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", recordings_dir=str(recordings)
    )
    older = _record_and_stop(controller)
    audio = controller._request_audio_by_token[older][0]
    newer = _record_and_stop(controller)
    assert newer != older

    controller._on_transcription_ready(_GAP_TEXT, request_token=older)

    [entry] = history.load()
    kept = Path(entry.source_audio_path)
    assert kept.parent == recordings and kept.read_bytes() == audio
    controller.shutdown()
    _ = app


def test_a_gap_transcript_whose_audio_is_archived_still_keeps_its_own_copy(
    monkeypatch, tmp_path
):
    """With "Archive every recording" the audio is also in the archive, and
    the entry still links a copy of its own (owner's decision 2026-10-23), a
    `kept_*` file that "Keep Recordings" never counts or prunes: part of the
    recording returned no text (lead's decision 2026-11-25). (The fake capture
    writes no archive file, so the pruning is exercised on archive-named
    files made here.)"""
    controller, app, history, audio, recordings = (
        _a_dictation_whose_transcript_has_a_gap(
            monkeypatch, tmp_path, save_all_recordings=True, recordings_max_count=1
        )
    )

    [entry] = history.load()
    kept = Path(entry.source_audio_path)
    assert kept.parent == recordings
    assert KEPT_RECORDING_NAME_RE.fullmatch(kept.name), kept.name
    assert kept.read_bytes() == audio
    os.utime(kept, (1_800_000_000, 1_800_000_000))
    for index in range(3):
        archived = recordings / f"recording_20260101_000000_00000{index}.wav"
        archived.write_bytes(b"x")
        os.utime(archived, (1_800_000_100 + index, 1_800_000_100 + index))

    controller._prune_recordings(str(recordings), 2)

    assert kept.exists(), "a kept copy is never pruned"
    archived = [
        path
        for path in recordings.iterdir()
        if ARCHIVED_RECORDING_NAME_RE.fullmatch(path.name)
    ]
    assert len(archived) == 2
    assert controller._last_recording_store.load() is None, "completed as usual"
    controller.shutdown()
    _ = app


def test_a_job_without_a_recording_id_still_gets_a_copy_of_its_gap_audio(
    monkeypatch, tmp_path
):
    """The managed store refused the recording (a full disk), so the job has no
    recording id, marks nothing, and its audio exists only in memory. The copy
    cannot be saved without an id (`UnfinishedRecordingStore.save` refuses an
    empty one), so it gets one of its own, as the quit road's copies do, and
    the language tag is the job's own selection."""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        language_mode="de",
        recordings_dir=str(recordings),
    )

    def _refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(controller._last_recording_store, "save_recording", _refuse)
    token = _record_and_stop(controller)
    assert controller._jobs[token].source_recording_id == ""
    audio = controller._request_audio_by_token[token][0]

    controller._on_transcription_ready(_GAP_TEXT, request_token=token)

    [entry] = history.load()
    kept = Path(entry.source_audio_path)
    assert kept.parent == recordings and kept.read_bytes() == audio
    assert kept.name.endswith(".de.wav")
    controller.shutdown()
    _ = app


def test_a_gap_transcript_whose_history_write_was_refused_keeps_the_managed_recording(
    monkeypatch, tmp_path
):
    """The copy was made, but no entry links it, so nothing in the app leads
    to it: the managed recording stays kept (marked failed), reachable from
    Import and offered by the next start, instead of completing and being
    deleted with the setting off. The slot is the audio's home then, so the
    copy -- a file no entry names -- is deleted."""

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    controller, app, history, _audio, recordings = (
        _a_dictation_whose_transcript_has_a_gap(
            monkeypatch,
            tmp_path,
            before_delivery=lambda _controller, history: monkeypatch.setattr(
                history, "add_entry", _refuse
            ),
        )
    )

    assert history.load() == []
    # The copy left; the recording is secured in the unfinished folder
    # because its transcript is in no History entry (2026-11-25), so the next
    # recording overwriting the slot cannot lose it.
    [secured] = _files_kept_anywhere(controller, recordings)
    assert secured.parent == controller._unfinished_recording_store.directory
    store = controller._last_recording_store
    state = store.load()
    assert state is not None and state.status == "failed"
    assert store.selectable_path() is not None
    controller.shutdown()
    _ = app


def test_a_refused_history_write_keeps_a_gap_copy_the_slot_cannot_hold(
    monkeypatch, tmp_path, caplog
):
    """The older dictation finishes behind a newer one (the background road),
    whose recording replaced it in the managed slot, and History refuses the
    entry: the copy is the only audio of the gap, so it stays -- as an
    unfinished recording the next start offers, not as a kept copy, because
    its transcript is in no History entry -- and the log names the file. The
    newer recording is not relabeled."""
    caplog.set_level(logging.WARNING)
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", recordings_dir=str(recordings)
    )
    older = _record_and_stop(controller)
    audio = controller._request_audio_by_token[older][0]
    newer = _record_and_stop(controller)

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    monkeypatch.setattr(history, "add_entry", _refuse)

    controller._on_transcription_ready(_GAP_TEXT, request_token=older)

    assert history.load() == []
    [kept] = _files_kept_anywhere(controller, recordings)
    assert kept.parent == controller._unfinished_recording_store.directory
    assert kept.name.startswith("unfinished_") and kept.read_bytes() == audio
    assert str(kept) in caplog.text, "the log names the only copy of the audio"
    state = controller._last_recording_store.load()
    assert state is not None
    assert state.recording_id == controller._jobs[newer].source_recording_id
    assert state.status != "failed", "the newer recording is not relabeled"
    controller.shutdown()
    _ = app


def test_a_plain_transcript_with_a_refused_history_write_still_completes_the_recording(
    monkeypatch, tmp_path
):
    """Negative control: only a transcript whose audio must be kept (a gap, a
    language fallback) holds the managed recording back when its entry is
    refused, and a plain one whose text did not get delivered (the next test).
    A plain dictation that was pasted completes as before."""

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    monkeypatch.setattr(history, "add_entry", _refuse)
    token = _record_and_stop(controller)

    controller._on_transcription_ready("a plain transcript", request_token=token)

    assert history.load() == []
    assert controller._last_recording_store.load() is None
    controller.shutdown()
    _ = app


def test_a_transcript_neither_saved_nor_pasted_keeps_the_managed_recording(
    monkeypatch, tmp_path
):
    """History refused the entry and the paste failed as well, so the text
    exists only in memory (the not-inserted rows) and the recording is the only
    other source of it. Completing the slot deleted that audio with "keep last
    recording" off; it is marked failed instead, as for a gap."""

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=FakeTextInserter(should_fail=True),
    )
    monkeypatch.setattr(history, "add_entry", _refuse)
    token = _record_and_stop(controller)

    controller._on_transcription_ready("a plain transcript", request_token=token)

    assert history.load() == []
    assert [row.text for row in controller._undelivered_inserts] == [
        "a plain transcript"
    ]
    store = controller._last_recording_store
    state = store.load()
    assert state is not None and state.status == "failed"
    assert store.audio_path.is_file()
    controller.shutdown()
    _ = app


def test_a_streaming_tail_neither_saved_nor_pasted_keeps_the_managed_recording(
    monkeypatch, tmp_path
):
    """The same for a streaming dictation whose final insertion failed: the
    words already in the document are not the tail, and with the entry refused
    the whole text exists only in memory."""

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        inserter=FakeTextInserter(should_fail=True),
    )
    monkeypatch.setattr(history, "add_entry", _refuse)
    assert controller._persist_last_recording_audio(b"RIFF-streamed", "auto")
    token = 5
    controller._register_transcription_job(
        token,
        controller._settings,
        "streaming",
        source_recording_id=controller._last_persisted_recording_id,
    )
    controller._active_request_token = token
    controller._active_session_mode = "streaming"
    controller._streaming_recording = True
    controller._stream_text_state.committed_text = "erster teil"
    controller._stream_text_state.live_text = "erster teil"

    controller._on_transcription_ready("erster teil zweiter teil", request_token=token)

    assert history.load() == []
    store = controller._last_recording_store
    state = store.load()
    assert state is not None and state.status == "failed"
    assert store.audio_path.is_file()
    controller.shutdown()
    _ = app


def test_a_gap_transcript_whose_archive_copy_failed_keeps_the_managed_recording(
    monkeypatch, tmp_path
):
    """With "Archive every recording" the job already carries the archive's
    path, but `_prune_recordings` deletes that file after enough newer
    recordings, so it is no copy: the entry links it, and when the real copy
    failed the slot must stay, or the audio is gone after the next prune.
    (The fake capture writes no archive file; the job still carries its path.)"""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        recordings_dir=str(recordings),
        save_all_recordings=True,
    )

    def _refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(controller._unfinished_recording_store, "save", _refuse)
    token = _record_and_stop(controller)
    assert controller._jobs[token].source_audio_path, "the archive's path"

    controller._on_transcription_ready(_GAP_TEXT, request_token=token)

    [entry] = history.load()
    assert entry.source_audio_path, "the entry links the archive's file"
    store = controller._last_recording_store
    state = store.load()
    assert state is not None and state.status == "failed"
    assert store.selectable_path() is not None
    controller.shutdown()
    _ = app


def test_a_fallback_retry_with_a_gap_keeps_one_copy(monkeypatch, tmp_path):
    """Both reasons to keep the audio at once: the copy the fallback made is
    the one the entry links, and the gap does not make a second."""
    controller, app, _tray, history, audio, recordings = (
        _a_retry_under_cohere_that_finished(
            monkeypatch, tmp_path, recorded="auto", text=_GAP_TEXT
        )
    )

    [entry] = history.load()
    [kept] = list(recordings.iterdir())
    assert Path(entry.source_audio_path) == kept
    assert kept.read_bytes() == audio
    controller.shutdown()
    _ = app


def test_a_transcript_without_a_gap_keeps_no_copy(monkeypatch, tmp_path):
    """Negative control: only a gap changes what is kept."""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        recordings_dir=str(recordings),
    )
    token = _record_and_stop(controller)

    controller._on_transcription_ready("a plain transcript", request_token=token)

    [entry] = history.load()
    assert entry.source_audio_path == ""
    assert not recordings.exists()
    store = controller._last_recording_store
    assert store.load() is None and store.selectable_path() is None
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "failure",
    [OSError("disk full"), RuntimeError("unexpected")],
    ids=["oserror", "runtimeerror"],
)
def test_a_gap_transcript_whose_copy_failed_keeps_the_managed_recording(
    monkeypatch, tmp_path, failure
):
    """The copy failed, by the disk or by anything else: nothing is linked and
    the delivery goes on, and the managed recording stays kept as before
    (marked failed)."""
    recordings = tmp_path / "recordings"
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", recordings_dir=str(recordings)
    )

    def _refuse(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(controller._unfinished_recording_store, "save", _refuse)
    token = _record_and_stop(controller)

    controller._on_transcription_ready(_GAP_TEXT, request_token=token)

    [entry] = history.load()
    assert entry.text == _GAP_TEXT and entry.source_audio_path == ""
    store = controller._last_recording_store
    state = store.load()
    assert state is not None and state.status == "failed"
    assert store.selectable_path() is not None
    controller.shutdown()
    _ = app


def test_a_failed_retry_keeps_the_recordings_language(monkeypatch, tmp_path):
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    token = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token)
    controller.set_language_mode("de")
    assert controller.retry_last_transcription() is True
    controller._on_transcription_failed(
        "boom again", request_token=controller._active_request_token
    )
    controller.set_language_mode("fr")

    assert controller.retry_last_transcription() is True

    retry_job = controller._jobs[controller._active_request_token]
    assert retry_job.settings.language_mode == "en"
    controller.shutdown()
    _ = app


def test_retry_of_a_recording_with_no_known_language_uses_the_current_one(
    monkeypatch, tmp_path
):
    """Audio the store never received (no id) or an id this process has no
    language for: nothing to pin, so the language selected now applies."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    controller.set_language_mode("de")
    for recording_id in ("", "from-an-earlier-run"):
        controller._hold_failed_audio_for_retry(b"RIFF-unknown", recording_id)

        assert controller.retry_last_transcription() is True

        retry_job = controller._jobs[controller._active_request_token]
        assert retry_job.settings.language_mode == "de"
    controller.shutdown()
    _ = app


def test_the_recordings_language_is_stored_with_its_audio(monkeypatch, tmp_path):
    """Retry after a restart reads it from the managed last recording."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    _record_and_stop(controller)
    controller.set_language_mode("de")
    _record_and_stop(controller)

    state = controller._last_recording_store.load()

    assert state is not None and state.language_mode == "de"
    controller.shutdown()
    _ = app


_RETRY_ALREADY_RUNNING = (
    "A retry of this recording is already running with the same settings; "
    "cancel it first to retry again."
)


def _a_failed_recording_with_its_retry_running(
    monkeypatch, tmp_path, **settings_overrides
):
    """One dictation failed and its Retry is in flight (a deferred worker)."""
    controller, app, overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", **settings_overrides
    )
    token = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token)
    assert controller.retry_last_transcription() is True
    first_retry = controller._jobs[controller._active_request_token]
    return controller, app, overlay, history, first_retry


def test_a_second_retry_is_ignored_while_the_first_runs_with_the_same_engine_and_model(
    monkeypatch, tmp_path, caplog
):
    """Owner decision 2026-10-17: the same audio to the same provider twice
    costs money twice and makes no sense. The press is answered -- on the
    tray, since the overlay shows the running retry -- and logged, and nothing
    is stopped or submitted."""
    caplog.set_level(logging.INFO)
    controller, app, overlay, history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    submitted = len(controller._executor.calls)
    painted = list(overlay.states)

    assert controller.retry_last_transcription() is False

    assert len(controller._executor.calls) == submitted
    assert list(controller._jobs) == [first.token]
    assert first.aborting is False
    assert controller._active_request_token == first.token
    assert overlay.states == painted
    assert tray == [_RETRY_ALREADY_RUNNING]
    assert "retry_ignored_duplicate" in caplog.text
    assert history.load() == []
    assert controller._last_failed_wav_bytes, "the slot keeps the recording"
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    "change",
    [{"engine": "groq"}, {"model_size": "large-v3"}],
    ids=["another engine", "another model"],
)
def test_a_retry_with_another_engine_or_model_is_allowed_while_the_first_runs(
    monkeypatch, tmp_path, change
):
    """The user changed settings meanwhile: that is a different request. The
    running one is stopped, as a retry always did, and a late result of it
    goes to history only."""
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    controller._settings = replace(controller._settings, **change)
    submitted = len(controller._executor.calls)

    assert controller.retry_last_transcription() is True

    second = controller._jobs[controller._active_request_token]
    assert second.token != first.token
    assert (second.engine, second.model) != (first.engine, first.model)
    assert first.aborting is True
    assert len(controller._executor.calls) == submitted + 1
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("before", "change"),
    [
        pytest.param({}, {"custom_vocabulary": "Kubernetes"}, id="vocabulary"),
        pytest.param({"engine": "deepgram"}, {"deepgram_region": "eu"}, id="region"),
        pytest.param(
            {
                "engine": "azure",
                "azure_endpoint": "https://a.cognitiveservices.azure.com",
            },
            {"azure_endpoint": "https://b.cognitiveservices.azure.com"},
            id="azure endpoint",
        ),
        pytest.param(
            {"engine": "custom", "custom_endpoint": "https://one.example/v1"},
            {"custom_endpoint": "https://two.example/v1"},
            id="custom endpoint",
        ),
    ],
)
def test_a_retry_with_other_request_settings_is_allowed_while_the_first_runs(
    monkeypatch, tmp_path, before, change
):
    """The same request is the same audio to the same provider *as configured*:
    vocabulary, region and endpoint decide what the provider receives, as the
    engine and model do. A first retry sent with other values is not the one
    the user waits for, so the new one replaces it like an engine change does."""
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path, **before)
    )
    controller._settings = replace(controller._settings, **change)
    submitted = len(controller._executor.calls)

    assert controller.retry_last_transcription() is True

    second = controller._jobs[controller._active_request_token]
    assert second.token != first.token
    assert first.aborting is True
    assert len(controller._executor.calls) == submitted + 1
    controller.shutdown()
    _ = app


def test_a_retry_after_the_key_was_replaced_is_allowed_while_the_first_runs(
    monkeypatch, tmp_path
):
    """A replaced key never shows in the settings (`invalidate_transcriber_
    credentials`); a retry running with the old one is not the same request."""
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path, engine="groq")
    )
    assert controller.retry_last_transcription() is False

    controller.invalidate_transcriber_credentials(["groq"])

    assert controller.retry_last_transcription() is True
    assert first.aborting is True
    controller.shutdown()
    _ = app


def test_a_retry_in_another_selected_language_is_allowed_for_an_unknown_recording(
    monkeypatch, tmp_path
):
    """Where the recording's own language is unknown the selected one decides
    what the provider is asked for, so a change of it is a different request."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    controller._hold_failed_audio_for_retry(b"RIFF-unknown", "")
    assert controller.retry_last_transcription() is True
    first = controller._jobs[controller._active_request_token]
    assert controller.retry_last_transcription() is False

    controller.set_language_mode("de")

    assert controller.retry_last_transcription() is True
    assert first.aborting is True
    controller.shutdown()
    _ = app


def test_a_retry_with_an_unrelated_setting_changed_is_still_a_duplicate(
    monkeypatch, tmp_path
):
    """Only what the provider receives counts: a saved opacity or history size
    is no reason to pay for the same request twice."""
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    controller._settings = replace(
        controller._settings, overlay_opacity_percent=40, history_max_items=7
    )

    assert controller.retry_last_transcription() is False

    assert first.aborting is False
    controller.shutdown()
    _ = app


def test_the_duplicate_notice_never_repaints_an_overlay_no_session_owns(
    monkeypatch, tmp_path
):
    """A newer dictation was canceled while the retry kept running: no session
    owns the overlay (`_active_request_token` is None), which is when
    `show_overlay_error` paints. A red Error with a Retry button over a retry
    that is running invites the very click this guard answers, so the notice
    goes to the tray alone."""
    controller, app, overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    newer = _record_and_stop(controller)
    controller.cancel_queued_transcription(newer)
    assert controller._active_request_token is None
    assert first.token in controller._jobs and first.aborting is False
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    painted = list(overlay.states)

    assert controller.retry_last_transcription() is False

    assert tray == [_RETRY_ALREADY_RUNNING]
    assert overlay.states == painted
    assert first.aborting is False
    controller.shutdown()
    _ = app


def test_retry_works_again_after_the_first_retry_failed(monkeypatch, tmp_path):
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    assert controller.retry_last_transcription() is False
    controller._on_transcription_failed("still down", request_token=first.token)
    assert first.token not in controller._jobs

    assert controller.retry_last_transcription() is True

    assert controller._jobs[controller._active_request_token].token != first.token
    controller.shutdown()
    _ = app


def test_audio_recorded_during_a_download_that_then_fails_waits_in_the_retry_slot(
    monkeypatch, tmp_path
):
    """Batch dictation is allowed while the model downloads. When the download
    (and so the load) fails, the queued recording fails with the preload's text,
    which says what to do, and its audio is in the Retry slot -- nothing is lost."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    token = _record_and_stop(controller)
    failure = (
        "Could not download small (~486 MB); it is not on this PC yet. Connect to "
        "the internet and open Settings > Models to download it, or choose a model "
        "that is already on this PC under Settings > Transcription."
    )
    controller._record_model_preload_result(
        controller._model_preload_key(controller._settings), 1, failure
    )
    failed: list[tuple[int, str]] = []
    controller.transcription_failed.connect(
        lambda request_token, message: failed.append((request_token, message))
    )

    controller._transcribe_worker(token, b"RIFF", controller._settings)
    assert failed == [(token, failure)]
    controller._on_transcription_failed(failure, request_token=token)

    assert controller.retry_last_transcription() is True
    controller.shutdown()
    _ = app


def test_retry_works_again_once_the_first_retry_finished(monkeypatch, tmp_path):
    """A finished retry resolves its failure, and the older failure behind it
    comes forward: a different recording, so not a duplicate, although the
    audio bytes and the engine are the same."""
    controller, app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    token_a = _record_and_stop(controller)
    id_a = controller._jobs[token_a].source_recording_id
    controller._on_transcription_failed("down", request_token=token_a)
    token_b = _record_and_stop(controller)
    controller._on_transcription_failed("down", request_token=token_b)
    assert controller.retry_last_transcription() is True
    first = controller._jobs[controller._active_request_token]
    assert controller.retry_last_transcription() is False

    controller._on_transcription_ready("text of B", request_token=first.token)

    assert first.token not in controller._jobs
    assert [entry.text for entry in history.load()] == ["text of B"]
    assert controller.retry_last_transcription() is True
    assert (
        controller._jobs[controller._active_request_token].source_recording_id == id_a
    )
    controller.shutdown()
    _ = app


def test_a_retry_of_another_failed_recording_is_not_a_duplicate(monkeypatch, tmp_path):
    """Two recordings can carry the same bytes; the recording is the identity
    (bytes and id, as the slot retires), not the audio alone."""
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    token_c = _record_and_stop(controller)
    controller._on_transcription_failed("down", request_token=token_c)
    # Same bytes as the retry in flight, another recording.
    assert controller._request_audio_by_token[first.token][0] == (
        controller._last_failed_wav_bytes
    )
    assert controller._last_failed_recording_id != first.source_recording_id

    assert controller.retry_last_transcription() is True

    third = controller._jobs[controller._active_request_token]
    assert third.token not in (first.token, token_c)
    assert third.source_recording_id != first.source_recording_id
    assert first.aborting is False
    controller.shutdown()
    _ = app


def test_a_retry_running_behind_a_newer_dictation_still_blocks_a_duplicate(
    monkeypatch, tmp_path
):
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    _record_and_stop(controller)
    assert first.token in controller._jobs
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)

    assert controller.retry_last_transcription() is False

    assert first.aborting is False
    assert tray == [_RETRY_ALREADY_RUNNING]
    controller.shutdown()
    _ = app


def test_a_canceled_retry_does_not_block_the_next_one(monkeypatch, tmp_path):
    """Cancel, then Retry again, is a deliberate sequence: the user stopped the
    first request and wants another."""
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    controller.cancel_current_action()
    assert first.aborting is True

    assert controller.retry_last_transcription() is True

    assert controller._jobs[controller._active_request_token].token != first.token
    controller.shutdown()
    _ = app


def test_a_changed_request_retry_stops_the_running_retry_without_the_overlay_token(
    monkeypatch, tmp_path
):
    """The retry stops the jobs working on its own recording, not whichever job
    holds the overlay's token. Retry 1 lost the token when a newer dictation was
    recorded and cancelled; a changed retry then left it running, and both
    delivered: two history entries and two pastes of one text."""
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    newer = _record_and_stop(controller)
    controller.cancel_queued_transcription(newer)
    assert controller._active_request_token is None
    assert first.aborting is False
    controller._settings = replace(controller._settings, engine="groq")

    assert controller.retry_last_transcription() is True

    second = controller._jobs[controller._active_request_token]
    assert second.token != first.token
    assert first.aborting is True, "retry 1 keeps running beside its replacement"
    controller.shutdown()
    _ = app


def test_a_retry_never_stops_a_job_of_another_recording(monkeypatch, tmp_path):
    """A retry of an older failure used to stop whatever held the active token:
    the newest dictation, which then went to history only and was never pasted.
    It is left running; the retry takes the overlay and queues behind it, and
    Cancel on the overlay cancels the retry."""
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    token_a = _record_and_stop(controller)
    id_a = controller._jobs[token_a].source_recording_id
    controller._on_transcription_failed("down", request_token=token_a)
    token_b = _record_and_stop(controller)
    newest = controller._jobs[token_b]
    assert controller._active_request_token == token_b

    assert controller.retry_last_transcription() is True

    retry = controller._jobs[controller._active_request_token]
    assert retry.token not in (token_a, token_b)
    assert retry.source_recording_id == id_a
    assert newest.aborting is False
    assert newest.background_delivery == "insert", "the newest dictation was diverted"
    assert overlay.states[-1][0] == "Processing"
    controller.cancel_current_action()
    assert retry.aborting is True
    assert newest.aborting is False
    controller.shutdown()
    _ = app


def test_a_changed_retry_beside_a_newer_dictation_replaces_only_its_own_job(
    monkeypatch, tmp_path
):
    controller, app, _overlay, _history, first = (
        _a_failed_recording_with_its_retry_running(monkeypatch, tmp_path)
    )
    newer = controller._jobs[_record_and_stop(controller)]
    assert controller._active_request_token == newer.token
    controller._settings = replace(controller._settings, engine="groq")

    assert controller.retry_last_transcription() is True

    assert first.aborting is True
    assert newer.aborting is False
    assert newer.background_delivery == "insert"
    controller.shutdown()
    _ = app


def test_a_retry_waits_for_a_streaming_finalize_instead_of_stopping_it(
    monkeypatch, tmp_path
):
    """A pending streaming finalize owns the session (`_streaming_recording`),
    and only its own result clears it: left running while the retry takes the
    overlay's token, its result would be handled as a background one and the
    session would stay open for good (a new recording is refused while it is).
    It cannot be left running and cannot be stopped without diverting the
    newest dictation, so the retry is refused until the finalize has ended."""
    controller, app, _overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    token_a = _record_and_stop(controller)
    controller._on_transcription_failed("down", request_token=token_a)
    controller._settings = replace(controller._settings, mode="streaming")
    token_b = _record_and_stop(controller)
    finalize = controller._jobs[token_b]
    assert finalize.mode == "streaming" and controller._streaming_recording is True
    tray: list[str] = []
    controller.busy_overlay_error.connect(tray.append)
    submitted = len(controller._executor.calls)

    assert controller.retry_last_transcription() is False

    assert finalize.aborting is False
    assert controller._active_request_token == token_b
    assert len(controller._executor.calls) == submitted
    assert tray and "finaliz" in tray[-1], tray
    assert controller._last_failed_wav_bytes, "the slot keeps the recording"
    controller.shutdown()
    _ = app


def test_queue_rows_name_the_language_each_recording_was_made_in(monkeypatch, tmp_path):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert", language_mode="en"
    )
    _record_and_stop(controller)
    controller.set_language_mode("de")
    _record_and_stop(controller)
    controller.set_language_mode("auto")
    _record_and_stop(controller)

    labels = [label for _token, label in overlay.queue_updates[-1]]
    assert [label.split(" · ")[-3] for label in labels] == ["EN", "DE", "Auto"]
    controller.shutdown()
    _ = app


def _a_running_dictation_and_a_retry_that_took_the_overlay(
    monkeypatch, tmp_path, *, mode
):
    """W failed, N2 was dictated after it and is still transcribing, and the
    Retry of W has taken the overlay's token (R). Returns the controller, the
    app, the overlay, the inserter, the history and the three tokens."""
    controller, app, overlay, inserter, _focus, history = _make_queue_controller(
        monkeypatch, tmp_path, mode=mode
    )
    token_w = _record_and_stop(controller)
    controller._on_transcription_failed("boom", request_token=token_w)
    token_n2 = _record_and_stop(controller)
    assert controller.retry_last_transcription() is True
    token_r = controller._active_request_token
    assert token_r not in (token_w, token_n2)
    assert controller._jobs[token_n2].aborting is False
    return controller, app, overlay, inserter, history, (token_n2, token_r)


def test_a_new_recording_applies_history_only_to_every_job_in_flight(
    monkeypatch, tmp_path
):
    """`concurrent_transcription_mode` is about the transcriptions in flight
    when a recording starts, not about the job the overlay shows. It acted on
    the overlay's token only, which the Retry had taken: the dictation still
    transcribing kept inserting although the mode said history only, and the
    retry was the one demoted."""
    controller, app, _overlay, inserter, history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode="history"
        )
    )

    controller.start_recording()

    assert controller._jobs[token_n2].background_delivery == "history"
    assert controller._jobs[token_r].background_delivery == "history"
    controller._on_transcription_ready("transcript N2", request_token=token_n2)
    assert inserter.calls == []
    assert not controller._deferred_background_results
    assert [entry.text for entry in history.load()] == ["transcript N2"]
    controller.shutdown()
    _ = app


def test_a_new_recording_in_cancel_mode_stops_the_dictation_and_the_retry(
    monkeypatch, tmp_path
):
    """Cancel mode stopped the retry instead of the dictation. Both are
    transcriptions in flight, so both are stopped; a result that still
    arrives goes to history."""
    controller, app, _overlay, _inserter, _history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode="cancel"
        )
    )

    controller.start_recording()

    assert controller._jobs[token_n2].aborting is True
    assert controller._jobs[token_r].aborting is True
    controller.shutdown()
    _ = app


def test_in_cancel_mode_a_stopped_retry_keeps_its_audio_until_a_result_arrives(
    monkeypatch, tmp_path
):
    """What the docs promise for a retry the cancel mode stopped: until a result
    arrives, its failed recording is still the retry slot (another Retry can
    run it); a result that still arrives goes to History only and resolves the
    failure like any delivery, so the slot is empty afterwards."""
    controller, app, _overlay, inserter, history, (_token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode="cancel"
        )
    )

    controller.start_recording()

    assert controller._jobs[token_r].aborting is True
    assert controller._last_failed_wav_bytes, "still held for another Retry"
    controller._on_transcription_ready("late retry text", request_token=token_r)
    assert [entry.text for entry in history.load()] == ["late retry text"]
    assert inserter.calls == [], "history only"
    assert controller._last_failed_wav_bytes == b"", "the delivery resolved it"
    controller.shutdown()
    _ = app


def test_a_new_recording_leaves_every_job_alone_in_insert_mode(monkeypatch, tmp_path):
    """Negative control: `insert` is the default and changes nothing."""
    controller, app, _overlay, _inserter, _history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode="insert"
        )
    )

    controller.start_recording()

    for token in (token_n2, token_r):
        job = controller._jobs[token]
        assert job.background_delivery == "insert" and job.aborting is False
    controller.shutdown()
    _ = app


def test_a_new_recording_does_not_touch_a_result_that_is_already_waiting(
    monkeypatch, tmp_path
):
    """A finished result waiting to be pasted is not in flight: the mode is
    about compute, and the paste it waits for is decided by its own
    delivery."""
    controller, app, _overlay, _inserter, _history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode="history"
        )
    )
    waiting = controller._jobs[token_n2]
    waiting.insertion_deferred = True

    controller.start_recording()

    assert waiting.background_delivery == "insert" and waiting.aborting is False
    assert controller._jobs[token_r].background_delivery == "history"
    controller.shutdown()
    _ = app


def _refuse_for_the_model(controller, monkeypatch):
    """The model the settings select failed to load: the start is refused."""
    monkeypatch.setattr(
        controller, "_model_preload_failure", lambda _settings: "The model failed."
    )


def _refuse_for_streaming(controller, _monkeypatch):
    """Streaming is selected on an engine that has none: the start is refused."""
    controller._settings = replace(
        controller._settings, engine="openai", mode="streaming"
    )


def _fail_the_batch_microphone(controller, monkeypatch):
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCaptureFails)


def _fail_the_batch_capture_build(controller, monkeypatch):
    def _raise(*_args, **_kwargs):
        raise RuntimeError("no capture")

    monkeypatch.setattr(controller, "_build_audio_capture", _raise)


def _fail_the_streaming_microphone(controller, monkeypatch):
    controller._settings = replace(controller._settings, mode="streaming")
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCaptureFails)


@pytest.mark.parametrize("mode", ["history", "cancel"])
@pytest.mark.parametrize(
    "spoil_the_start",
    [
        _refuse_for_the_model,
        _refuse_for_streaming,
        _fail_the_batch_microphone,
        _fail_the_batch_capture_build,
        _fail_the_streaming_microphone,
    ],
)
def test_a_start_that_does_not_happen_leaves_the_jobs_in_flight_alone(
    monkeypatch, tmp_path, mode, spoil_the_start
):
    """The mode was applied at the top of `start_recording`, before the
    refusals and before the microphone opened, so a start that was refused or
    whose microphone did not open still demoted (history) or stopped (cancel)
    every transcription in flight, and nothing was recorded for it."""
    controller, app, _overlay, _inserter, _history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode=mode
        )
    )
    spoil_the_start(controller, monkeypatch)

    controller.start_recording()

    assert controller._audio_capture is None, "no recording started"
    for token in (token_n2, token_r):
        job = controller._jobs[token]
        assert job.background_delivery == "insert" and job.aborting is False
    controller.shutdown()
    _ = app


@pytest.mark.parametrize(
    ("mode", "streaming"),
    [("history", False), ("history", True), ("cancel", False), ("cancel", True)],
)
def test_a_recording_that_started_applies_the_mode_batch_or_streaming(
    monkeypatch, tmp_path, mode, streaming
):
    """The other side of the same rule: once the microphone is open, in
    either mode, the jobs in flight meet the configured mode."""
    controller, app, _overlay, _inserter, _history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode=mode
        )
    )
    if streaming:
        controller._settings = replace(controller._settings, mode="streaming")

    controller.start_recording()

    assert controller._audio_capture is not None, "the recording started"
    for token in (token_n2, token_r):
        job = controller._jobs[token]
        if mode == "history":
            assert job.background_delivery == "history" and job.aborting is False
        else:
            assert job.aborting is True
    controller.shutdown()
    _ = app


def test_a_finished_dictation_pastes_at_once_while_a_retry_holds_the_overlay(
    monkeypatch, tmp_path
):
    """N2 was recorded after W, so its token is older than the retry's, and it
    waited for the retry to finish -- minutes with a local model -- before it
    pasted. The retry is an older recording's text, not the live session the
    wait keeps coherent: whichever finishes first pastes first, and the retry
    pastes when it is done."""
    controller, app, overlay, inserter, _history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode="insert"
        )
    )
    processing = overlay.states[-1]

    controller._on_transcription_ready("transcript N2", request_token=token_n2)

    assert [call[0] for call in inserter.calls] == ["transcript N2"]
    assert not controller._deferred_background_results
    assert overlay.states[-1] == processing, "the retry keeps the overlay"
    controller._on_transcription_ready("retry of W", request_token=token_r)
    assert [call[0] for call in inserter.calls] == ["transcript N2", "retry of W"]
    controller.shutdown()
    _ = app


def test_a_finished_dictation_still_waits_for_a_newer_dictation(monkeypatch, tmp_path):
    """Negative control: behind a newer dictation that holds the overlay a
    finished older result is still held, so the two paste in recording
    order."""
    controller, app, _overlay, inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    token_a = _record_and_stop(controller)
    token_b = _record_and_stop(controller)

    controller._on_transcription_ready("transcript A", request_token=token_a)

    assert inserter.calls == []
    assert controller._deferred_background_results
    controller._on_transcription_ready("transcript B", request_token=token_b)
    assert [call[0] for call in inserter.calls] == ["transcript A transcript B"]
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("cancel", ["current", "row"])
def test_canceling_a_retry_says_it_was_the_retry(monkeypatch, tmp_path, cancel):
    """The dictation behind it is still transcribing; "Transcription
    canceled." read as if that one had stopped."""
    controller, app, overlay, _inserter, _history, (token_n2, token_r) = (
        _a_running_dictation_and_a_retry_that_took_the_overlay(
            monkeypatch, tmp_path, mode="insert"
        )
    )

    if cancel == "current":
        controller.cancel_current_action()
    else:
        controller.cancel_queued_transcription(token_r)

    assert overlay.states[-1] == ("Done", "Retry canceled.")
    assert controller._jobs[token_n2].aborting is False
    controller.shutdown()
    _ = app


def test_canceling_a_dictation_still_says_transcription_canceled(monkeypatch, tmp_path):
    controller, app, overlay, _inserter, _focus, _history = _make_queue_controller(
        monkeypatch, tmp_path, mode="insert"
    )
    _record_and_stop(controller)

    controller.cancel_current_action()

    assert overlay.states[-1] == ("Done", "Transcription canceled.")
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("finalize", [False, True])
@pytest.mark.parametrize("repeat", [True, False])
def test_quit_keeps_a_provider_partial_before_qt_dispatch(
    monkeypatch, tmp_path, finalize, repeat
):
    controller, _app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, "earlier", engine="soniox", finalize=False
        )
    )
    try:
        runtime = controller._active_stream_transcriber
        assert runtime.on_partial is not None
        if finalize:
            controller.stop_recording()
        worker = threading.Thread(target=runtime.on_partial, args=("last words",))
        worker.start()
        worker.join(3)
        assert not worker.is_alive()
        if repeat:
            # The prior A and B signals can arrive before the final A's
            # queued slot. They cannot retire a fresh publication by value.
            token = controller._stream_session_token
            controller._on_stream_partial_result(token, "last words")
            controller._on_stream_partial_result(token, "different words")
        controller.shutdown()
        assert [entry.text for entry in history.load()] == ["last words"]
        assert not inserter.calls
        assert len(controller._unfinished_recording_store.list_recordings()) == 1
    finally:
        controller.shutdown()


@pytest.mark.parametrize(
    "ending", ["cancel-live", "cancel-finalize", "runtime-error", "empty-final"]
)
def test_stream_ending_keeps_latest_provider_partial_before_qt_dispatch(
    monkeypatch, tmp_path, ending
):
    controller, app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, "earlier words", engine="soniox", finalize=False
        )
    )
    try:
        runtime = controller._active_stream_transcriber
        controller._stream_connect_thread.join(3)
        assert runtime.on_partial is not None
        if ending in {"cancel-finalize", "empty-final"}:
            controller.stop_recording()
        request = controller._active_request_token
        session = controller._stream_session_token

        worker = threading.Thread(target=runtime.on_partial, args=("newest words",))
        worker.start()
        worker.join(3)
        assert not worker.is_alive()
        assert controller._current_streaming_partial_text() == "earlier words"

        if ending == "runtime-error":
            controller._on_stream_runtime_failed(session, "the socket died")
        elif ending == "empty-final":
            controller._on_transcription_ready_result(request, "")
        else:
            controller.cancel_current_action()
            if ending == "cancel-finalize":
                controller._on_transcription_canceled_result(request)
        app.processEvents()

        assert [entry.text for entry in history.load()] == ["newest words"]
        expected_pastes = ["newest words"] if ending == "empty-final" else []
        assert [call[0] for call in inserter.calls] == expected_pastes
    finally:
        controller.shutdown()


@pytest.mark.parametrize("ending", ["finalizer-failure", "quit"])
def test_canceled_finalize_keeps_the_partial_sealed_at_cancel(
    monkeypatch, tmp_path, ending
):
    controller, app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, "live words", finalize=False
        )
    )
    entered_stop = threading.Event()
    finish_stop = threading.Event()
    finalizer = None

    def stop_stream_cancellable(_cancel_check):
        entered_stop.set()
        assert finish_stop.wait(3)
        raise TranscriptionError("inference failed while finalizing")

    try:
        controller._stream_connect_thread.join(3)
        runtime = controller._active_stream_transcriber
        assert runtime.on_partial is not None
        monkeypatch.setattr(
            runtime, "stop_stream_cancellable", stop_stream_cancellable, raising=False
        )
        controller.stop_recording()
        job = controller._jobs[controller._active_request_token]
        worker_fn, args, kwargs = controller._executor.calls[0]
        finalizer = threading.Thread(target=worker_fn, args=args, kwargs=kwargs)
        finalizer.start()
        assert entered_stop.wait(3)
        runtime.on_partial("older post-stop words")
        assert job.post_stop_partial == "older post-stop words"

        latest = "newer post-stop words waiting in Qt"
        publisher = threading.Thread(target=runtime.on_partial, args=(latest,))
        publisher.start()
        publisher.join(3)
        assert not publisher.is_alive()
        controller.cancel_current_action()
        assert history.load() == []

        if ending == "quit":
            controller.shutdown()
        else:
            controller.start_recording()
            next_capture = controller._audio_capture
            assert next_capture is not None
        finish_stop.set()
        finalizer.join(3)
        assert not finalizer.is_alive()
        app.processEvents()

        assert [entry.text for entry in history.load()] == [latest]
        assert not inserter.calls
        if ending == "finalizer-failure":
            assert controller._audio_capture is next_capture
            assert controller._last_transcript == ""
    finally:
        finish_stop.set()
        if finalizer is not None:
            finalizer.join(3)
        controller.shutdown()


def test_canceled_stream_ready_result_wins_without_touching_the_next_stream(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, _focus, history = (
        _streaming_controller_with_live_text(
            monkeypatch, tmp_path, "first preview", engine="soniox", finalize=False
        )
    )
    try:
        controller._stream_connect_thread.join(3)
        old_partial = controller._active_stream_transcriber.on_partial
        assert old_partial is not None
        controller.stop_recording()
        old_request = controller._active_request_token
        old_partial("first delivered preview")

        worker = threading.Thread(target=old_partial, args=("first queued preview",))
        worker.start()
        worker.join(3)
        assert not worker.is_alive()
        controller.cancel_current_action()

        controller.start_recording()
        controller._stream_connect_thread.join(3)
        next_capture = controller._audio_capture
        next_runtime = controller._active_stream_transcriber
        assert next_capture is not None
        assert next_runtime.on_partial is not None
        next_runtime.on_partial("second preview")
        old_partial("retired stream preview")
        controller._on_transcription_ready_result(old_request, "first final")
        app.processEvents()

        assert controller._audio_capture is next_capture
        assert controller._current_streaming_partial_text() == "second preview"
        assert [entry.text for entry in history.load()] == ["first final"]
        assert not inserter.calls
    finally:
        controller.shutdown()


@pytest.mark.parametrize("archive", ["enabled", "disabled", "blocked"])
def test_failed_live_stream_partial_survives_archive_rotation(
    monkeypatch, tmp_path, archive
):
    recordings = tmp_path / "recordings"
    controller, _app, _overlay, _inserter, _focus, history = _make_queue_controller(
        monkeypatch,
        tmp_path,
        mode="insert",
        save_all_recordings=archive != "disabled",
        recordings_dir=str(recordings),
        recordings_max_count=1,
    )
    if archive == "blocked":
        recordings.write_bytes(b"not a directory")
    monkeypatch.setattr(
        FakeCapture, "save_wav", lambda _self, path, audio: path.write_bytes(audio)
    )
    try:
        controller._settings = replace(controller._settings, mode="streaming")
        controller.start_recording()
        controller._audio_capture._wav_bytes = b"RIFF-first"
        controller._stream_text_state.live_text = "partial"
        controller._on_stream_runtime_failed(
            controller._stream_session_token, "stream died"
        )
        [entry] = history.load()
        controller._settings = replace(controller._settings, mode="batch")
        _record_and_stop(controller)
        assert Path(entry.source_audio_path).read_bytes() == b"RIFF-first"
    finally:
        controller.shutdown()
