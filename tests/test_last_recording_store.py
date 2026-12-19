from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from stt_app import persistence
from stt_app.last_recording_store import LastRecordingStore


def test_save_and_complete_without_keep_clears_files(tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )

    store.save_recording(b"RIFF", keep_after_success=False)
    store.mark_transcribing(engine="openai", model="whisper-1", mode="batch")
    store.mark_completed()

    assert store.audio_path.exists() is False
    assert store.state_path.exists() is False


def test_save_and_complete_with_keep_preserves_audio(tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )

    store.save_recording(b"RIFF", keep_after_success=True)
    store.mark_completed()

    state = store.load()
    assert state is not None
    assert state.recording_id
    assert state.status == "completed"
    assert store.selectable_path() == store.audio_path
    assert store.has_recoverable_recording() is False


def test_conditional_transition_does_not_modify_a_newer_recording(tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    first = store.save_recording(
        b"RIFF-first", keep_after_success=False, language_mode="de"
    )
    snapshot = store.snapshot_managed_recording(store.audio_path)
    assert snapshot is not None
    assert snapshot.recording_id == first.recording_id
    assert snapshot.audio_bytes == b"RIFF-first"
    assert snapshot.language_mode == "de"
    assert snapshot.status == "captured"

    second = store.save_recording(b"RIFF-second", keep_after_success=False)

    assert (
        store.mark_failed(
            "stale failure",
            expected_recording_id=snapshot.recording_id,
        )
        is False
    )
    assert (
        store.mark_transcribing(
            engine="openai",
            model="gpt-4o-transcribe",
            mode="import",
            expected_recording_id=snapshot.recording_id,
        )
        is False
    )
    assert store.mark_completed(expected_recording_id=snapshot.recording_id) is False
    assert store.mark_skipped(expected_recording_id=snapshot.recording_id) is None
    assert (
        store.mark_canceled(
            "stale cancel",
            expected_recording_id=snapshot.recording_id,
        )
        is False
    )
    current = store.load()
    assert current is not None
    assert current.recording_id == second.recording_id
    assert current.status == "captured"
    assert current.error == ""
    assert store.audio_path.read_bytes() == b"RIFF-second"

    # The current id is the one every mark accepts.
    assert (
        store.mark_canceled(
            "canceled by its own job",
            expected_recording_id=second.recording_id,
        )
        is True
    )
    current = store.load()
    assert current is not None
    assert current.status == "canceled"
    assert current.error == "canceled by its own job"
    assert store.mark_skipped(expected_recording_id=second.recording_id) is None


@pytest.mark.parametrize(
    ("phase", "has_previous"),
    [
        ("before_metadata", True),
        ("before_audio", False),
        ("before_audio", True),
        ("after_audio", True),
    ],
)
def test_restart_recovers_a_recording_after_an_interrupted_save(
    tmp_path, monkeypatch, phase, has_previous
):
    paths = {
        "audio_path": tmp_path / "last_recording.wav",
        "state_path": tmp_path / "last_recording.json",
    }
    writer = LastRecordingStore(**paths)
    previous_id = ""
    if has_previous:
        previous_id = writer.save_recording(
            b"RIFF-previous", keep_after_success=False
        ).recording_id
    write_text = persistence.atomic_write_text
    replace = Path.replace

    def interrupt_metadata(path, value, **kwargs):
        if (
            phase == "before_metadata" and path.name == "last_recording.json.pending"
        ) or (phase == "after_audio" and path == paths["state_path"]):
            raise SystemExit(1)
        return write_text(path, value, **kwargs)

    def interrupt_audio(path, target):
        if phase == "before_audio" and target == paths["audio_path"]:
            raise SystemExit(1)
        return replace(path, target)

    with monkeypatch.context() as fault:
        fault.setattr(persistence, "atomic_write_text", interrupt_metadata)
        fault.setattr(Path, "replace", interrupt_audio)
        with pytest.raises(SystemExit):
            writer.save_recording(
                b"RIFF-new", keep_after_success=True, language_mode="de"
            )

    restarted = LastRecordingStore(**paths)
    assert restarted.selectable_path() == paths["audio_path"]
    assert restarted.has_recoverable_recording() is True
    state = restarted.load()
    assert state is not None
    assert state.recording_id not in {"", previous_id}
    assert state.keep_after_success is True
    assert state.language_mode == ("" if phase == "before_metadata" else "de")
    assert restarted.mark_completed(expected_recording_id=previous_id) is False
    snapshot = restarted.snapshot_managed_recording(paths["audio_path"])
    assert snapshot is not None
    assert snapshot.recording_id == state.recording_id
    assert snapshot.audio_bytes == b"RIFF-new"
    assert LastRecordingStore(**paths).load() == state


@pytest.mark.parametrize("blocked", ["primary", "backup"])
def test_a_refused_metadata_write_never_rebinds_new_audio_to_an_old_id(
    tmp_path, monkeypatch, blocked
):
    paths = {
        "audio_path": tmp_path / "last_recording.wav",
        "state_path": tmp_path / "last_recording.json",
    }
    state_path = paths["state_path"]
    backup_path = persistence.backup_path(state_path)
    writer = LastRecordingStore(**paths)
    previous = writer.save_recording(b"RIFF-previous", keep_after_success=False)
    write_text = persistence.atomic_write_text
    blocked_path = state_path if blocked == "primary" else backup_path

    def refuse(path, value, **kwargs):
        if path == blocked_path:
            raise PermissionError("metadata held by another process")
        return write_text(path, value, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(persistence, "atomic_write_text", refuse)
        current = writer.save_recording(
            b"RIFF-current", keep_after_success=False, language_mode="de"
        )
        if blocked == "backup":
            state_path.unlink()
        restarted = LastRecordingStore(**paths)
        assert restarted.load() == current
        assert (
            restarted.mark_completed(expected_recording_id=previous.recording_id)
            is False
        )
        assert paths["audio_path"].read_bytes() == b"RIFF-current"

    assert restarted.load() == current
    assert json.loads(backup_path.read_text(encoding="utf-8"))["recording_id"] == (
        current.recording_id
    )
    assert restarted.mark_completed(expected_recording_id=current.recording_id) is True
    assert restarted.load() is None


@pytest.mark.parametrize("blocked_file", ["metadata", "current_wav", "pending_wav"])
def test_unreadable_recording_files_prevent_installing_pending_audio(
    tmp_path, monkeypatch, files_no_read_gets_past, blocked_file
):
    paths = {
        "audio_path": tmp_path / "last_recording.wav",
        "state_path": tmp_path / "last_recording.json",
    }
    writer = LastRecordingStore(**paths)
    previous = writer.save_recording(b"RIFF-previous", keep_after_success=False)
    staged_audio = paths["audio_path"].with_suffix(".wav.pending")
    pending_state = paths["state_path"].with_suffix(".json.pending")
    replace = Path.replace

    def interrupt_install(path, target):
        if path == staged_audio:
            raise SystemExit(1)
        return replace(path, target)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "replace", interrupt_install)
        with pytest.raises(SystemExit):
            writer.save_recording(b"RIFF-current", keep_after_success=False)

    stored_files = [*paths.values(), persistence.backup_path(paths["state_path"])]
    stored_files.extend((staged_audio, pending_state))
    before = {path: path.read_bytes() for path in stored_files}
    restarted = LastRecordingStore(**paths)
    blocked_path = {
        "metadata": paths["state_path"],
        "current_wav": paths["audio_path"],
        "pending_wav": staged_audio,
    }[blocked_file]
    with files_no_read_gets_past(blocked_path):
        with pytest.raises(persistence.StoreUnavailableError):
            restarted.load_for_edit()
        with pytest.raises(persistence.StoreUnavailableError):
            restarted.clear(expected_recording_id=previous.recording_id)

    assert {path: path.read_bytes() for path in stored_files} == before
    recovered = restarted.snapshot_managed_recording(paths["audio_path"])
    assert recovered is not None
    assert recovered.audio_bytes == b"RIFF-current"
    assert recovered.recording_id != previous.recording_id


def test_unreadable_primary_blocks_start_of_a_replacement(
    tmp_path, files_no_read_gets_past
):
    paths = {
        "audio_path": tmp_path / "last_recording.wav",
        "state_path": tmp_path / "last_recording.json",
    }
    state_path = paths["state_path"]
    backup_path = persistence.backup_path(state_path)
    writer = LastRecordingStore(**paths)
    previous = writer.save_recording(b"RIFF-previous", keep_after_success=False)
    old_metadata = (state_path.read_bytes(), backup_path.read_bytes())

    with files_no_read_gets_past(state_path):
        with pytest.raises(persistence.StoreUnavailableError):
            writer.save_recording(b"RIFF-current", keep_after_success=False)
        restarted = LastRecordingStore(**paths)
        with pytest.raises(persistence.StoreUnavailableError):
            restarted.mark_completed(expected_recording_id=previous.recording_id)
        assert paths["audio_path"].read_bytes() == b"RIFF-previous"

    assert (state_path.read_bytes(), backup_path.read_bytes()) == old_metadata
    assert restarted.load() == previous


def test_pending_cleanup_failure_does_not_roll_back_a_committed_status(
    tmp_path, monkeypatch
):
    paths = {
        "audio_path": tmp_path / "last_recording.wav",
        "state_path": tmp_path / "last_recording.json",
    }
    store = LastRecordingStore(**paths)
    pending_path = tmp_path / "last_recording.json.pending"
    unlink = Path.unlink

    def refuse_pending_cleanup(path, **kwargs):
        if path == pending_path:
            raise PermissionError("pending metadata held by another process")
        return unlink(path, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "unlink", refuse_pending_cleanup)
        recorded = store.save_recording(b"RIFF-current", keep_after_success=True)
        assert pending_path.is_file()
        assert store.mark_completed(expected_recording_id=recorded.recording_id) is True
        restarted = LastRecordingStore(**paths)
        assert restarted.load().status == "completed"
        assert restarted.has_recoverable_recording() is False
        snapshot = restarted.snapshot_managed_recording(paths["audio_path"])
        assert snapshot is not None
        assert snapshot.status == "completed"

    assert restarted.load().status == "completed"
    assert not pending_path.exists()


def test_clear_failure_preserves_state_for_a_later_retry(tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    state = store.save_recording(b"RIFF-audio", keep_after_success=False)
    store.audio_path.unlink()
    store.audio_path.mkdir()

    assert store.clear(expected_recording_id=state.recording_id) is False
    assert store.state_path.is_file()
    loaded = store.load()
    assert loaded is not None
    assert loaded.recording_id == state.recording_id


def test_orphaned_audio_without_state_is_treated_as_recoverable(tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    store.audio_path.write_bytes(b"RIFF")

    state = store.load()

    assert state is not None
    assert state.status == "captured"
    assert store.has_recoverable_recording() is True


def test_selectable_path_uses_newest_archived_recording(tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    store.save_recording(b"RIFF-old", keep_after_success=True)
    store.mark_completed()
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    archived = archive_dir / "recording_20260428_101500_000000.wav"
    archived.write_bytes(b"RIFF-new")
    os.utime(store.audio_path, (100, 100))
    os.utime(archived, (200, 200))

    assert store.selectable_path(archive_dir) == archived


def test_selectable_path_ignores_files_that_are_not_archived_recordings(tmp_path):
    """The recordings folder also holds the copies the controller keeps for
    History (`unfinished_<stamp>_<id>.wav`), which a count never prunes and
    which can be newer than the newest dictation's archive file. Only the
    archive's own names are candidates for "Use last recording"."""
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    archived = archive_dir / "recording_20260428_101500_000000.wav"
    kept_copy = archive_dir / "unfinished_20260428_101600_rec-1.de.wav"
    for path in (archived, kept_copy):
        path.write_bytes(b"RIFF")
    os.utime(archived, (100, 100))
    os.utime(kept_copy, (200, 200))

    assert store.selectable_path(archive_dir) == archived


def test_selectable_path_keeps_managed_recording_when_it_is_newer(tmp_path):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    store.save_recording(b"RIFF-new", keep_after_success=True)
    store.mark_completed()
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    archived = archive_dir / "recording_20260428_101500_000000.wav"
    archived.write_bytes(b"RIFF-old")
    os.utime(store.audio_path, (300, 300))
    os.utime(archived, (200, 200))

    assert store.selectable_path(archive_dir) == store.audio_path


@pytest.mark.parametrize("status", ["failed", "skipped"])
def test_selectable_path_prefers_the_untranscribed_managed_recording(tmp_path, status):
    store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    state = store.save_recording(b"RIFF-untranscribed", keep_after_success=False)
    if status == "failed":
        store.mark_failed("provider failed")
    else:
        store.mark_skipped(expected_recording_id=state.recording_id)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    archived = archive_dir / "recording_20260428_101500_000000.wav"
    archived.write_bytes(b"RIFF-newer-mtime")
    os.utime(store.audio_path, (100, 100))
    os.utime(archived, (200, 200))

    assert store.selectable_path(archive_dir) == store.audio_path
    assert store.has_recoverable_recording() is (status == "failed")


def test_the_language_a_recording_was_made_in_survives_a_restart(tmp_path):
    """Retry pins the recording's language, also after the app was restarted:
    a new store instance on the same files answers it, through every mark."""
    paths = {
        "audio_path": tmp_path / "last_recording.wav",
        "state_path": tmp_path / "last_recording.json",
    }
    store = LastRecordingStore(**paths)
    state = store.save_recording(b"RIFF", keep_after_success=False, language_mode="de")
    assert state.language_mode == "de"
    store.mark_transcribing(engine="openai", model="gpt-transcribe", mode="batch")
    store.mark_failed("provider down")

    restarted = LastRecordingStore(**paths).load()

    assert restarted is not None
    assert restarted.language_mode == "de"
    assert restarted.status == "failed"


def test_a_state_file_from_before_the_language_was_stored_still_loads(tmp_path):
    """A file the previous version wrote has no `language_mode`: it reads as
    unknown (""), which Retry answers with the language selected now."""
    paths = {
        "audio_path": tmp_path / "last_recording.wav",
        "state_path": tmp_path / "last_recording.json",
    }
    paths["audio_path"].write_bytes(b"RIFF")
    paths["state_path"].write_text(
        json.dumps(
            {
                "schema_version": 1,
                "audio_path": str(paths["audio_path"]),
                "recording_id": "rec-old",
                "created_at": "2026-10-01T10:00:00+00:00",
                "status": "failed",
                "keep_after_success": False,
                "engine": "openai",
                "model": "gpt-transcribe",
                "mode": "batch",
                "error": "provider down",
                "transcription_started_at": "",
                "completed_at": "",
            }
        ),
        encoding="utf-8",
    )
    store = LastRecordingStore(**paths)

    state = store.load()

    assert state is not None
    assert state.recording_id == "rec-old"
    assert state.language_mode == ""
    # The next write keeps working and does not invent a language.
    assert store.mark_failed("again") is True
    reloaded = store.load()
    assert reloaded is not None and reloaded.language_mode == ""
