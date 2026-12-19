"""Audio retention decisions of 2026-11-24 (D1-D4).

D1: a recording without any signal is not archived. D2: the recordings count
never prunes a file a queued or running transcription still needs. D3: kept
copies are outside the archive count. D4: a recording
without a transcript is in a durable file before the managed slot is
overwritten, and that file goes once the transcript is in History.
"""

import concurrent.futures
import logging
import os
import threading
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from conftest import (
    FakeCapture,
    FakeOverlay,
    FakeSettingsStore,
    FakeStreamingTranscriber,
    FakeTextInserter,
    FakeWindowFocusHelper,
    make_controller,
)
from speech_fixtures import room_tone, wav_bytes

from stt_app.app_paths import ARCHIVED_RECORDING_NAME_RE, KEPT_RECORDING_NAME_RE
from stt_app.config import FALLBACK_HOTKEY, RETRY_OLDER_FAILURES_MAX
from stt_app.last_recording_store import LastRecordingStore
from stt_app.main import _adopt_recoverable_last_recording
from stt_app.settings_store import AppSettings
from stt_app.silero_vad import SpeechCheck, SpeechMeasurement
from stt_app.transcript_history import TranscriptHistoryEntry, TranscriptHistoryStore
from stt_app.unfinished_recordings import UnfinishedRecordingStore


class DeferredExecutor:
    """Captures submitted work without running it."""

    def __init__(self):
        self.calls = []

    def submit(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))

    def shutdown(self, wait=False, cancel_futures=False):
        pass


def _controller(monkeypatch, tmp_path, **settings_overrides):
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda _s, **kw: FakeStreamingTranscriber(),
    )
    FakeCapture.instances = []
    settings_overrides.setdefault("silence_gate_enabled", False)
    settings_overrides.setdefault("recordings_dir", str(tmp_path / "recordings"))
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        keep_transcript_in_clipboard=False,
        model_size="small",
        **settings_overrides,
    )
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        overlay=FakeOverlay(),
        text_inserter=FakeTextInserter(),
        window_focus_helper=FakeWindowFocusHelper(),
        history_store=TranscriptHistoryStore(tmp_path / "history.json"),
        last_recording_store=LastRecordingStore(
            audio_path=tmp_path / "last_recording.wav",
            state_path=tmp_path / "last_recording.json",
        ),
        unfinished_recording_store=unfinished,
        logger=logging.getLogger("test.recording_retention"),
    )
    controller._executor = DeferredExecutor()
    return controller, app, unfinished


def _record(controller, wav):
    controller.start_recording()
    FakeCapture.instances[-1]._wav_bytes = wav
    controller.stop_recording()
    return controller._active_request_token


_SPEECH_LIKE = wav_bytes(room_tone(2.0, rms=0.05, seed=3))


# --- D1 ----------------------------------------------------------------------


def test_a_recording_without_signal_is_not_archived(monkeypatch, tmp_path):
    controller, app, _unfinished = _controller(
        monkeypatch, tmp_path, save_all_recordings=True
    )

    _record(controller, wav_bytes(np.zeros(32000, dtype=np.int16)))

    # The fake capture records the archive write instead of making it.
    assert FakeCapture.instances[-1].last_saved_path is None
    # The managed slot still holds it, as before.
    assert (tmp_path / "last_recording.wav").is_file()
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("gate", ["level", "speech_check"])
def test_a_quiet_gated_recording_stays_selectable_without_startup_recovery(
    monkeypatch, tmp_path, gate
):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, silence_gate_enabled=True, save_last_wav=True
    )
    quiet = wav_bytes(room_tone(2.0, rms=0.0023 if gate == "level" else 0.02))
    if gate == "speech_check":
        measured = SpeechMeasurement(0.03, 0.0, 2.0, 2.0, True)
        monkeypatch.setattr(
            controller,
            "_measure_speech_for_silence_gate",
            lambda _wav: (SpeechCheck(measured, measured, 0.15), "measured"),
        )
    try:
        _record(controller, quiet)
        detail = controller._overlay.detail
        last = controller._last_recording_store
    finally:
        controller.shutdown()

    restarted = LastRecordingStore(
        audio_path=last.audio_path, state_path=last.state_path
    )
    assert _adopt_recoverable_last_recording(restarted, None, unfinished) == ""
    assert unfinished.list_recordings() == []
    assert restarted.selectable_path() == last.audio_path
    assert restarted.audio_path.read_bytes() == quiet
    assert "Transcription skipped" in detail
    assert "Settings -> Import Audio -> Use last recording" in detail
    _ = app


def test_a_quiet_gated_recording_survives_rotation_without_accessing_disabled_archive(
    monkeypatch, tmp_path
):
    controller, app, unfinished = _controller(
        monkeypatch,
        tmp_path,
        silence_gate_enabled=True,
        language_mode="de",
        recordings_dir=str(tmp_path / "disabled_archive"),
    )
    quiet = wav_bytes(room_tone(2.0, rms=0.001))

    _record(controller, quiet)
    first = controller._last_recording_store.load()
    _record(controller, _SPEECH_LIKE)

    assert controller._last_recording_store.load().recording_id != first.recording_id
    assert unfinished.list_recordings() == []
    assert not (tmp_path / "disabled_archive").exists()
    [kept] = (tmp_path / "recordings").glob(f"kept_*_{first.recording_id}.de.wav")
    assert kept.read_bytes() == quiet
    controller.shutdown()
    _ = app


def test_import_audio_transcribes_the_selected_skipped_recording(monkeypatch, tmp_path):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, silence_gate_enabled=True, save_last_wav=True
    )
    quiet = wav_bytes(room_tone(2.0, rms=0.0023))
    last = controller._last_recording_store
    transcribed = []

    def transcribe(_self, audio_source):
        transcribed.append(audio_source)
        return "Quiet words"

    monkeypatch.setattr(FakeStreamingTranscriber, "transcribe_batch", transcribe)
    try:
        _record(controller, quiet)
        assert controller._last_failed_wav_bytes == b""
        selected = last.selectable_recording()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            controller._executor = executor
            assert controller.transcribe_audio_file(
                str(selected.path), expected_recording_id=selected.recording_id
            ) == (True, "Quiet words")
        assert transcribed == [quiet]
        assert unfinished.list_recordings() == []
        assert last.load().status == "completed"
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("recovery_works", [True, False])
def test_rotation_secures_the_previous_skipped_slot_or_preserves_both_clips(
    monkeypatch, tmp_path, recovery_works
):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, silence_gate_enabled=True
    )
    quiet = wav_bytes(room_tone(2.0, rms=0.0023))
    next_quiet = wav_bytes(room_tone(2.0, rms=0.001))
    last = controller._last_recording_store
    tray = []
    controller.busy_overlay_error.connect(tray.append)
    try:
        _record(controller, quiet)
        first = last.load()
        (tmp_path / "recordings").write_bytes(b"not a directory")
        if not recovery_works:
            unfinished.directory.write_bytes(b"not a directory")
        _record(controller, next_quiet)
        if recovery_works:
            assert last.load().recording_id != first.recording_id
            assert last.audio_path.read_bytes() == next_quiet
            assert unfinished.find(first.recording_id).path.read_bytes() == quiet
        else:
            assert last.load() == first
            assert last.audio_path.read_bytes() == quiet
            assert controller._last_failed_wav_bytes == next_quiet
            assert controller._last_failed_recording_id != first.recording_id
            assert any("Use Retry" in detail for detail in tray)
    finally:
        controller.shutdown()
    _ = app


def _refuse_recording_write(*_args, **_kwargs):
    raise PermissionError("recording write refused")


def test_an_unsaved_quiet_skip_is_secured_immediately_for_recovery(
    monkeypatch, tmp_path
):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, silence_gate_enabled=True, language_mode="de"
    )
    last = controller._last_recording_store
    monkeypatch.setattr(last, "save_recording", _refuse_recording_write)
    (tmp_path / "recordings").write_bytes(b"not a directory")
    quiet = wav_bytes(room_tone(2.0, rms=0.0023))
    try:
        _record(controller, quiet)
        [saved] = unfinished.list_recordings()
        assert saved.path.read_bytes() == quiet
        assert saved.language_mode == "de"
        assert saved.recording_id == controller._last_failed_recording_id
    finally:
        controller.shutdown()
    _ = app


def test_archiving_keeps_the_quiet_clip_when_marking_its_status_fails(
    monkeypatch, tmp_path
):
    archive = tmp_path / "archive"
    controller, app, _unfinished = _controller(
        monkeypatch,
        tmp_path,
        silence_gate_enabled=True,
        save_all_recordings=True,
        recordings_dir=str(archive),
    )
    last = controller._last_recording_store
    monkeypatch.setattr(last, "mark_skipped", _refuse_recording_write)
    quiet = wav_bytes(room_tone(2.0, rms=0.0023))
    try:
        _record(controller, quiet)
        assert "status could not be saved" in controller._overlay.detail
        assert last.has_recoverable_recording()
        [kept] = archive.glob("kept_*wav")
        assert kept.read_bytes() == quiet
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("source", ["configured", "fallback", "disabled", "different"])
def test_importing_a_kept_copy_only_resolves_the_same_recording(
    monkeypatch, tmp_path, source
):
    archive = tmp_path / "archive"
    controller, app, unfinished = _controller(
        monkeypatch,
        tmp_path,
        silence_gate_enabled=True,
        save_all_recordings=True,
        save_last_wav=False,
        recordings_dir=str(archive),
    )
    if source == "fallback":
        archive.write_bytes(b"not a directory")
    last = controller._last_recording_store
    monkeypatch.setattr(last, "mark_skipped", _refuse_recording_write)
    monkeypatch.setattr(
        FakeStreamingTranscriber, "transcribe_batch", lambda *_a: "Quiet words"
    )
    quiet = wav_bytes(room_tone(2.0, rms=0.0023))
    try:
        _record(controller, quiet)
        assert last.has_recoverable_recording()
        [kept] = tmp_path.rglob("kept_*.wav")
        if source == "disabled":
            controller._settings.save_all_recordings = False
        if source == "different":
            kept.write_bytes(_SPEECH_LIKE)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            controller._executor = executor
            assert controller.transcribe_audio_file(str(kept)) == (True, "Quiet words")
        assert kept.read_bytes() == (_SPEECH_LIKE if source == "different" else quiet)
        if source == "different":
            assert last.has_recoverable_recording()
            assert last.audio_path.read_bytes() == quiet
        else:
            assert not last.has_recoverable_recording()
            assert _adopt_recoverable_last_recording(last, None, unfinished) == ""
            assert unfinished.list_recordings() == []
    finally:
        controller.shutdown()
    _ = app


def test_skipped_audio_names_its_local_fallback_when_the_archive_fails(
    monkeypatch, tmp_path
):
    archive = tmp_path / "archive"
    archive.write_bytes(b"not a directory")
    controller, app, _unfinished = _controller(
        monkeypatch,
        tmp_path,
        silence_gate_enabled=True,
        save_all_recordings=True,
        recordings_dir=str(archive),
    )
    try:
        _record(controller, wav_bytes(room_tone(2.0, rms=0.0023)))
        [kept] = (tmp_path / "recordings").glob("kept_*.wav")
        assert str(kept) in controller._overlay.detail
        assert "Use last recording" in controller._overlay.detail
    finally:
        controller.shutdown()
    _ = app


@pytest.mark.parametrize("existing_copy", ["matching", "missing", "replaced"])
def test_archived_skipped_audio_survives_rotation_and_the_archive_limit(
    monkeypatch, tmp_path, existing_copy
):
    controller, app, unfinished = _controller(
        monkeypatch,
        tmp_path,
        silence_gate_enabled=True,
        save_all_recordings=True,
        recordings_max_count=1,
    )
    quiet = wav_bytes(room_tone(2.0, rms=0.001))
    monkeypatch.setattr(
        FakeCapture, "save_wav", lambda _self, path, wav: path.write_bytes(wav)
    )
    last = controller._last_recording_store
    recordings = tmp_path / "recordings"
    try:
        _record(controller, quiet)
        first = last.load()
        assert controller._executor.calls == [], "the gate skipped it"
        [original] = recordings.iterdir()
        assert KEPT_RECORDING_NAME_RE.fullmatch(original.name)
        assert original.read_bytes() == quiet
        if existing_copy == "missing":
            original.unlink()
        if existing_copy == "replaced":
            original.write_bytes(b"other audio")
        # Verify the archive using the state that would be read after restart.
        controller._last_recording_store = LastRecordingStore(
            audio_path=last.audio_path, state_path=last.state_path
        )
        token = _record(controller, _SPEECH_LIKE)
        controller._on_transcription_ready("Normal dictation", request_token=token)
        _record(controller, _SPEECH_LIKE)
        assert last.load().recording_id != first.recording_id
        assert unfinished.find(first.recording_id) is None
        [archived] = recordings.glob("recording_*.wav")
        assert ARCHIVED_RECORDING_NAME_RE.fullmatch(archived.name)
        kept = list(recordings.glob(f"kept_*{first.recording_id}*.wav"))
        assert len(kept) == (2 if existing_copy == "replaced" else 1)
        assert quiet in [path.read_bytes() for path in kept]
        if existing_copy == "replaced":
            assert original.read_bytes() == b"other audio"
    finally:
        controller.shutdown()
    _ = app


def test_stalled_microphone_without_signal_does_not_offer_retry(monkeypatch, tmp_path):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, silence_gate_enabled=True, save_all_recordings=True
    )
    last = controller._last_recording_store
    try:
        controller.start_recording()
        capture = FakeCapture.instances[-1]
        capture._wav_bytes = wav_bytes(np.zeros(32000, dtype=np.int16))
        controller._end_stalled_recording(capture, 2.0, False)
        assert "no signal" in controller._overlay.detail
        assert "Retry" not in controller._overlay.detail
        assert not controller._last_failed_wav_bytes
        assert not last.has_recoverable_recording()
    finally:
        controller.shutdown()
    assert _adopt_recoverable_last_recording(last, None, unfinished) == ""
    assert not unfinished.list_recordings()
    assert not (tmp_path / "recordings").exists()
    _ = app


def test_a_quiet_interrupted_recording_is_still_recoverable(monkeypatch, tmp_path):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, silence_gate_enabled=True
    )
    quiet = wav_bytes(room_tone(2.0, rms=0.0023))
    last = controller._last_recording_store
    try:
        controller.start_recording()
        capture = FakeCapture.instances[-1]
        capture._wav_bytes = quiet
        controller._end_stalled_recording(capture, 2.0, False)
        assert controller._overlay.state == "Error"
        assert last.has_recoverable_recording()
        first_id = last.load().recording_id
    finally:
        controller.shutdown()
    assert _adopt_recoverable_last_recording(last, None, unfinished) == ""
    assert unfinished.find(first_id).path.read_bytes() == quiet
    _ = app


@pytest.mark.parametrize("recovery_works", [True, False])
def test_a_quiet_interruption_with_a_locked_slot_keeps_its_own_audio(
    monkeypatch, tmp_path, recovery_works
):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, silence_gate_enabled=True, language_mode="de"
    )
    last = controller._last_recording_store
    prior = last.save_recording(b"old audio", keep_after_success=True)
    last.mark_completed(expected_recording_id=prior.recording_id)
    monkeypatch.setattr(last, "save_recording", _refuse_recording_write)
    if not recovery_works:
        monkeypatch.setattr(unfinished, "save", _refuse_recording_write)
    quiet = wav_bytes(room_tone(2.0, rms=0.0023))
    tray = []
    controller.busy_overlay_error.connect(tray.append)
    try:
        controller.start_recording()
        capture = FakeCapture.instances[-1]
        capture._wav_bytes = quiet
        controller._end_stalled_recording(capture, 2.0, False)
        retry_id = controller._last_failed_recording_id
        assert retry_id and retry_id != prior.recording_id
        assert controller._last_failed_wav_bytes == quiet
        assert last.audio_path.read_bytes() == b"old audio"
        if recovery_works:
            [saved] = unfinished.list_recordings()
            assert saved.recording_id == retry_id
            assert saved.language_mode == "de"
            assert saved.path.read_bytes() == quiet
        else:
            assert not unfinished.list_recordings()
            assert any("Use Retry" in detail for detail in tray)
    finally:
        controller.shutdown()
    _ = app


def test_a_gated_recording_without_signal_is_not_recovered(monkeypatch, tmp_path):
    controller, app, unfinished = _controller(
        monkeypatch,
        tmp_path,
        silence_gate_enabled=True,
        save_all_recordings=True,
        save_last_wav=True,
    )
    _record(controller, wav_bytes(np.zeros(32000, dtype=np.int16)))

    assert not controller._last_recording_store.has_recoverable_recording()
    assert unfinished.list_recordings() == []
    assert not (tmp_path / "recordings").exists()
    controller.shutdown()
    _ = app


# --- D2 / D3 -----------------------------------------------------------------


def _files(folder: Path, names_and_ages: list[tuple[str, int]]) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, age in names_and_ages:
        path = folder / name
        path.write_bytes(b"RIFF")
        os.utime(path, (1_800_000_000 + age, 1_800_000_000 + age))
        paths.append(path)
    return paths


def test_the_prune_skips_a_file_a_waiting_transcription_will_read(
    monkeypatch, tmp_path
):
    controller, app, _unfinished = _controller(monkeypatch, tmp_path)
    folder = tmp_path / "recordings"
    oldest, middle, newest = _files(
        folder,
        [
            ("recording_20261101_100000_000000.wav", 0),
            ("recording_20261101_110000_000000.wav", 1),
            ("recording_20261101_120000_000000.wav", 2),
        ],
    )

    with controller._audio_file_in_use(str(oldest)):
        controller._prune_recordings(str(folder), 2)

    assert oldest.exists(), "History's Retranscribe is about to read it"
    assert middle.exists(), "the newest two files always stay"
    assert newest.exists()
    # Released, it is pruned like any other file.
    controller._prune_recordings(str(folder), 1)
    assert not oldest.exists()
    controller.shutdown()
    _ = app


class _PruningExecutor:
    """Runs the import's work after a dictation ended and pruned the archive,
    which is what happens while a retranscription waits in the lane."""

    def __init__(self, controller, folder):
        self.controller = controller
        self.folder = folder
        self.read_paths = []

    def submit(self, fn, audio_source, *args, **kwargs):
        self.controller._prune_recordings(str(self.folder), 1)
        future = concurrent.futures.Future()
        self.read_paths.append(Path(audio_source).exists())
        future.set_result("transcript")
        return future

    def shutdown(self, wait=False, cancel_futures=False):
        pass


def test_a_queued_retranscription_keeps_its_archived_file(monkeypatch, tmp_path):
    # The known-limitations entry of 2026-10-23: the archive at its count, the
    # oldest file retranscribed, a dictation ending during the wait.
    controller, app, _unfinished = _controller(monkeypatch, tmp_path)
    folder = tmp_path / "recordings"
    oldest, newest = _files(
        folder,
        [
            ("recording_20261101_100000_000000.wav", 0),
            ("recording_20261101_120000_000000.wav", 1),
        ],
    )
    controller._executor = _PruningExecutor(controller, folder)

    ok, text = controller.transcribe_audio_file(str(oldest))

    assert (ok, text) == (True, "transcript")
    assert controller._executor.read_paths == [True]
    assert oldest.exists()
    assert newest.exists(), "the new recording remains available"
    controller._prune_recordings(str(folder), 1)
    assert not oldest.exists() and newest.exists()
    controller.shutdown()
    _ = app


def test_keep_recordings_prunes_only_archived_recordings(monkeypatch, tmp_path):
    # D3 taken back (lead, 2026-11-25): a kept copy is the audio of a
    # transcript with a gap or in a fallback language, so part of it was never
    # transcribed; with the limit at 1 the next recording deleted it.
    controller, app, _unfinished = _controller(monkeypatch, tmp_path)
    folder = tmp_path / "recordings"
    old_kept, untranscribed, old_archived, new_kept, new_archived = _files(
        folder,
        [
            ("kept_20261101_090000_rec-a.de.wav", 0),
            ("unfinished_20261101_093000_rec-b.wav", 1),
            ("recording_20261101_100000_000000.wav", 2),
            ("kept_20261101_110000_rec-c.wav", 3),
            ("recording_20261101_120000_000000.wav", 4),
        ],
    )

    controller._prune_recordings(str(folder), 1)

    assert not old_archived.exists(), "the archive's own files are counted"
    assert new_archived.exists()
    assert old_kept.exists() and new_kept.exists(), "kept copies are never pruned"
    assert untranscribed.exists(), "may be a recording nobody transcribed"
    controller.shutdown()
    _ = app


def test_a_kept_copy_is_named_kept(monkeypatch, tmp_path):
    controller, app, _unfinished = _controller(monkeypatch, tmp_path)

    kept = controller._keep_audio_with_transcript(
        _SPEECH_LIKE,
        recording_id="rec-1",
        recorded_at=datetime(2026, 11, 24, 10, 0, 0),  # noqa: DTZ001 (local wall clock, as the file names are)
        language_mode="de",
    )

    assert Path(kept).parent == tmp_path / "recordings"
    assert KEPT_RECORDING_NAME_RE.fullmatch(Path(kept).name), Path(kept).name
    controller.shutdown()
    _ = app


# --- D4 ----------------------------------------------------------------------


def test_a_queued_recording_is_in_a_durable_file_before_the_next_overwrites_the_slot(
    monkeypatch, tmp_path
):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    first = wav_bytes(room_tone(1.0, rms=0.05, seed=1))
    token_a = _record(controller, first)
    recording_a = controller._jobs[token_a].source_recording_id
    assert unfinished.list_recordings() == [], "the slot holds it for now"

    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))

    kept = unfinished.list_recordings()
    assert [item.recording_id for item in kept] == [recording_a]
    assert kept[0].path.read_bytes() == first

    # Its transcript reaches History: the copy goes.
    controller._on_transcription_ready("first text", request_token=token_a)
    assert unfinished.list_recordings() == []
    controller.shutdown()
    _ = app


def test_a_cancelled_queued_recording_drops_its_durable_copy(monkeypatch, tmp_path):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    token_a = _record(controller, _SPEECH_LIKE)
    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))
    assert len(unfinished.list_recordings()) == 1

    controller._on_transcription_canceled_result(token_a)

    assert unfinished.list_recordings() == []
    controller.shutdown()
    _ = app


def test_a_failure_held_for_retry_keeps_its_durable_copy_until_delivered(
    monkeypatch, tmp_path
):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    token_a = _record(controller, _SPEECH_LIKE)
    recording_a = controller._jobs[token_a].source_recording_id
    controller._on_transcription_failed("provider down", request_token=token_a)
    assert controller._last_failed_recording_id == recording_a

    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))

    assert [item.recording_id for item in unfinished.list_recordings()] == [recording_a]
    controller.shutdown()
    _ = app


def test_a_failure_pushed_out_of_the_retry_list_is_written_not_lost(
    monkeypatch, tmp_path
):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    held = RETRY_OLDER_FAILURES_MAX + 1
    for index in range(held + 1):
        controller._hold_failed_audio_for_retry(
            wav_bytes(room_tone(0.5, rms=0.05, seed=index)), f"rec-{index}"
        )

    assert [item.recording_id for item in unfinished.list_recordings()] == ["rec-0"]
    controller.shutdown()
    _ = app


_GAP_TEXT = "erster teil [no text returned for 0:16-0:31] dritter teil"


def test_a_gap_copy_whose_move_failed_is_never_released(monkeypatch, tmp_path):
    # The reviewer's sequence (2026-11-25): A is secured when B is recorded;
    # A delivers a gap transcript while the recordings folder cannot be
    # written (a disconnected drive, a full folder). The secured file is
    # what History links then, and it was deleted right after the write.
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    audio_a = wav_bytes(room_tone(1.0, rms=0.05, seed=1))
    token_a = _record(controller, audio_a)
    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))
    assert len(unfinished.list_recordings()) == 1
    blocker = tmp_path / "not-a-folder"
    blocker.write_bytes(b"x")
    monkeypatch.setattr(controller, "_resolve_recordings_dir", lambda: str(blocker))

    controller._on_transcription_ready(_GAP_TEXT, request_token=token_a)

    [entry] = controller._history_store.load()
    linked = Path(entry.source_audio_path)
    assert linked.is_file(), "History links the only audio of the gap"
    assert linked.read_bytes() == audio_a
    controller.shutdown()
    _ = app


def test_a_moved_gap_copy_leaves_no_secured_duplicate(monkeypatch, tmp_path):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    audio_a = wav_bytes(room_tone(1.0, rms=0.05, seed=1))
    token_a = _record(controller, audio_a)
    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))

    controller._on_transcription_ready(_GAP_TEXT, request_token=token_a)

    [entry] = controller._history_store.load()
    linked = Path(entry.source_audio_path)
    assert linked.parent == tmp_path / "recordings"
    assert linked.read_bytes() == audio_a
    assert unfinished.list_recordings() == [], "the secured file was moved, once"
    controller.shutdown()
    _ = app


def test_audio_whose_history_write_was_refused_stays_an_unfinished_recording(
    monkeypatch, tmp_path
):
    # The slot moved on, so the copy is the only audio, and its transcript is
    # not in History: it is a recording the startup notice must offer, not a
    # kept copy of a transcript.
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    audio_a = wav_bytes(room_tone(1.0, rms=0.05, seed=1))
    token_a = _record(controller, audio_a)
    recording_a = controller._jobs[token_a].source_recording_id
    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    monkeypatch.setattr(controller._history_store, "add_entry", _refuse)

    controller._on_transcription_ready(_GAP_TEXT, request_token=token_a)

    [offered] = unfinished.list_recordings()
    assert offered.recording_id == recording_a
    assert offered.path.read_bytes() == audio_a
    folder = tmp_path / "recordings"
    assert not folder.exists() or not any(folder.iterdir())
    controller.shutdown()
    _ = app


def test_a_failed_secure_write_tells_the_tray(monkeypatch, tmp_path):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    tray = []
    controller.busy_overlay_error.connect(tray.append)
    token_a = _record(controller, _SPEECH_LIKE)

    def _refuse(*_args, **_kwargs):
        raise OSError("folder not writable")

    monkeypatch.setattr(unfinished, "save", _refuse)

    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))

    assert len(tray) == 1, tray
    assert str(unfinished.directory) in tray[0]
    assert token_a in controller._request_audio_by_token, "still in memory"
    controller.shutdown()
    _ = app


def test_a_dropped_failure_that_cannot_be_written_stays_for_retry_and_tells_the_tray(
    monkeypatch, tmp_path
):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    tray = []
    controller.busy_overlay_error.connect(tray.append)

    def _refuse(*_args, **_kwargs):
        raise OSError("folder not writable")

    monkeypatch.setattr(unfinished, "save", _refuse)
    held = RETRY_OLDER_FAILURES_MAX + 1
    for index in range(held + 1):
        controller._hold_failed_audio_for_retry(
            wav_bytes(room_tone(0.5, rms=0.05, seed=index)), f"rec-{index}"
        )

    held_ids = [recording_id for _wav, recording_id in controller._older_failed_audio]
    assert "rec-0" in held_ids, "not written, so not dropped from memory"
    assert len(tray) == 1, tray
    assert str(unfinished.directory) in tray[0]
    controller.shutdown()
    _ = app


def test_a_gap_transcript_whose_copy_failed_keeps_the_secured_file(
    monkeypatch, tmp_path
):
    # The slot moved on to B, and A's gap copy could not be made: the secured
    # file is the only audio of the stretch the gap names.
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    audio_a = wav_bytes(room_tone(1.0, rms=0.05, seed=1))
    token_a = _record(controller, audio_a)
    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))
    [secured] = unfinished.list_recordings()

    def _refuse(*_args, **_kwargs):
        raise OSError("folder not readable")

    monkeypatch.setattr(unfinished, "find", _refuse)

    controller._on_transcription_ready(_GAP_TEXT, request_token=token_a)

    assert secured.path.read_bytes() == audio_a
    controller.shutdown()
    _ = app


def test_the_startup_notice_never_offers_a_file_history_links(monkeypatch, tmp_path):
    # Review round 2, A1: the gap's only audio stayed in the unfinished folder
    # (its move failed) and History (mode batch) links it there; the startup
    # notice matched only import entries, offered it, and its Delete or
    # Transcribe removed or moved the file the entry links.
    from stt_app.main import _without_transcribed_recordings

    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    audio_a = wav_bytes(room_tone(1.0, rms=0.05, seed=1))
    token_a = _record(controller, audio_a)
    _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=2)))
    blocker = tmp_path / "not-a-folder"
    blocker.write_bytes(b"x")
    monkeypatch.setattr(controller, "_resolve_recordings_dir", lambda: str(blocker))
    controller._on_transcription_ready(_GAP_TEXT, request_token=token_a)
    [entry] = controller._history_store.load()
    linked = Path(entry.source_audio_path)
    assert linked.parent == unfinished.directory
    controller.shutdown()

    offered = _without_transcribed_recordings(
        unfinished.list_recordings(), controller._history_store, unfinished
    )

    assert linked not in [item.path for item in offered]
    assert linked.read_bytes() == audio_a
    _ = app


def test_a_deferred_result_whose_history_write_was_refused_is_secured(
    monkeypatch, tmp_path
):
    # Review round 2, A2: A's gap transcript arrives while B records, so its
    # paste waits, and History refuses it; B's stop overwrote the slot without
    # securing A, because every deferred job counted as transcribed.
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    audio_a = wav_bytes(room_tone(1.0, rms=0.05, seed=1))
    token_a = _record(controller, audio_a)
    recording_a = controller._jobs[token_a].source_recording_id
    controller.start_recording()

    def _refuse(*_args, **_kwargs):
        raise OSError("history is read-only")

    monkeypatch.setattr(controller._history_store, "add_entry", _refuse)
    controller._on_transcription_ready(_GAP_TEXT, request_token=token_a)
    job = controller._jobs[token_a]
    assert job.insertion_deferred and job.history_refused

    FakeCapture.instances[-1]._wav_bytes = wav_bytes(room_tone(1.0, rms=0.05, seed=2))
    controller.stop_recording()

    secured = [
        item
        for item in unfinished.list_recordings()
        if item.recording_id == recording_a
    ]
    assert len(secured) == 1 and secured[0].path.read_bytes() == audio_a
    controller.shutdown()
    _ = app


def test_a_locked_archive_file_does_not_stop_the_prune(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    controller, app, _unfinished = _controller(monkeypatch, tmp_path)
    folder = tmp_path / "recordings"
    locked, middle, newest = _files(
        folder,
        [
            ("recording_20261101_100000_000000.wav", 0),
            ("recording_20261101_110000_000000.wav", 1),
            ("recording_20261101_120000_000000.wav", 2),
        ],
    )
    real_remove = os.remove

    def _remove(path):
        if Path(path) == locked:
            raise PermissionError("open in another program")
        real_remove(path)

    monkeypatch.setattr("stt_app.controller.os.remove", _remove)

    controller._prune_recordings(str(folder), 2)

    assert locked.exists()
    assert middle.exists(), "a locked older file never costs a kept newer recording"
    assert newest.exists()
    assert caplog.text.count("recording_prune_failed") == 1
    controller.shutdown()
    _ = app


@pytest.mark.parametrize("original_result", ["complete", "gap"])
def test_managed_import_keeps_audio_when_the_original_job_finishes(
    monkeypatch, tmp_path, original_result
):
    controller, app, unfinished = _controller(
        monkeypatch, tmp_path, save_last_wav=False, save_all_recordings=False
    )
    last = controller._last_recording_store
    audio = wav_bytes(room_tone(1.0, rms=0.05, seed=11))
    token = _record(controller, audio)
    first_id = last.load().recording_id
    queued_import = threading.Event()
    result = concurrent.futures.Future()
    sources = []
    imported = []
    submit = controller._executor.submit

    def hold_import(work, *args, **kwargs):
        if work == controller._transcribe_import_worker:
            sources.append(args[0])
            queued_import.set()
            return result
        return submit(work, *args, **kwargs)

    monkeypatch.setattr(controller._executor, "submit", hold_import)
    worker = threading.Thread(
        target=lambda: imported.append(
            controller.transcribe_audio_file(
                str(last.audio_path), expected_recording_id=first_id
            )
        ),
        daemon=True,
    )
    gap = " [no text returned for 0:00-0:01]"
    worker.start()
    try:
        assert queued_import.wait(5)
        assert sources == [audio]
        [secured] = unfinished.list_recordings()
        _record(controller, wav_bytes(room_tone(1.0, rms=0.05, seed=12)))
        assert last.load().recording_id != first_id
        controller._on_transcription_ready(
            "Original transcript" + (gap if original_result == "gap" else ""),
            request_token=token,
        )
        result.set_result("Imported transcript" + gap)
        worker.join(5)

        assert imported == [(True, "Imported transcript" + gap)]
        entries = controller._history_store.load()
        assert [entry.source_recording_id for entry in entries] == [first_id, first_id]
        assert Path(entries[-1].source_audio_path).read_bytes() == audio
        if original_result == "gap":
            assert Path(entries[0].source_audio_path).read_bytes() == audio
        assert secured.path.read_bytes() == audio
    finally:
        if not result.done():
            result.cancel()
        worker.join(5)
        controller.shutdown()
    _ = app


def test_finishing_a_dictation_cannot_delete_or_move_a_copy_history_owns(
    monkeypatch, tmp_path
):
    controller, app, unfinished = _controller(monkeypatch, tmp_path)
    recorded_at = datetime(2026, 11, 24, 10, 0, 0)  # noqa: DTZ001 (local recording time)
    path = unfinished.save(_SPEECH_LIKE, recording_id="rec-1", recorded_at=recorded_at)
    assert path is not None
    controller._secured_recordings["rec-1"] = path
    controller._history_store.add_entry(
        TranscriptHistoryEntry.new(
            text="Earlier import",
            engine="local",
            model="small",
            mode="import",
            source_audio_path=str(path),
        ),
        0,
    )
    try:
        kept = controller._keep_audio_with_transcript(
            _SPEECH_LIKE, recording_id="rec-1", recorded_at=recorded_at
        )
        assert Path(kept) == path
        controller._release_secured_recording("rec-1")
        assert path.read_bytes() == _SPEECH_LIKE
        assert controller._drop_unlinked_audio_copy(
            str(path), slot_keeps_audio=True
        ) == str(path)
        assert path.read_bytes() == _SPEECH_LIKE
    finally:
        controller.shutdown()
    _ = app
