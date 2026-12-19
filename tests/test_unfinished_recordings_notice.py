"""The startup notice of recordings an earlier session did not transcribe."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import pytest
from conftest import create_directory_alias
from PySide6 import QtCore, QtTest, QtWidgets

import stt_app.main as main_module
from stt_app.config import LANGUAGE_MODE_LABELS
from stt_app.last_recording_store import LastRecordingStore
from stt_app.transcript_history import TranscriptHistoryEntry, TranscriptHistoryStore
from stt_app.unfinished_recordings import UnfinishedRecordingStore
from stt_app.unfinished_recordings_dialog import UnfinishedRecordingsDialog, format_size


@pytest.mark.parametrize(
    ("size", "label"),
    [
        (None, "unknown"),
        (0, "0 B"),
        (800, "800 B"),
        (1024, "1 KB"),
        (1048063, "1023 KB"),
        (1048064, "1.0 MB"),
        (1048576, "1.0 MB"),
    ],
)
def test_recording_size_rounds_to_the_display_unit(size, label):
    assert format_size(size) == label


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def stores(tmp_path):
    last = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    history = TranscriptHistoryStore(path=tmp_path / "history.json")
    unfinished = UnfinishedRecordingStore(tmp_path / "unfinished")
    return last, history, unfinished


def _keep(unfinished, recording_id, audio=b"RIFF", stamp="2026-10-08T21:15:00"):
    unfinished.save(
        audio, recording_id=recording_id, recorded_at=datetime.fromisoformat(stamp)
    )
    return unfinished.find(recording_id)


def _history_entry(text, recording_id):
    return TranscriptHistoryEntry.new(
        text=text,
        engine="local",
        model="small",
        mode="import",
        source_recording_id=recording_id,
    )


def _offer(stores, tmp_path, transcribe=None, language_note=None):
    last, history, unfinished = stores
    return main_module._offer_unfinished_recordings(
        last_recording_store=last,
        history_store=history,
        unfinished_store=unfinished,
        transcribe=transcribe or (lambda _recording, _progress: (True, "text")),
        keep_dir=tmp_path / "recordings",
        language_note=language_note,
    )


def _wait_until(app, condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        app.processEvents()
        time.sleep(0.01)


def test_the_notice_lists_the_quits_recordings_and_the_last_recording(
    app, stores, tmp_path
):
    """The managed slot joins the list instead of getting its own prompt,
    and is handed over: marked completed, so it is not offered twice."""
    last, _history, unfinished = stores
    _keep(unfinished, "queued1", audio=b"RIFF-queued")
    state = last.save_recording(b"RIFF-last", keep_after_success=False)
    last.mark_transcribing(engine="local", model="small", mode="batch")

    dialog = _offer(stores, tmp_path)

    assert dialog is not None and dialog.isVisible()
    assert dialog.table.rowCount() == 2
    kept = {item.recording_id: item for item in unfinished.list_recordings()}
    assert kept[state.recording_id].path.read_bytes() == b"RIFF-last"
    assert last.has_recoverable_recording() is False
    assert not last.audio_path.exists(), "keep_after_success off: the copy is the one"
    dialog.close()


def test_a_blocked_default_archive_does_not_prevent_startup_recovery(
    app, stores, tmp_path
):
    last, history, unfinished = stores
    archive = tmp_path / "recordings"
    archive.write_bytes(b"not a directory")
    state = last.save_recording(b"RIFF-last", keep_after_success=False)

    dialog = main_module._offer_unfinished_recordings(
        last_recording_store=last,
        history_store=history,
        unfinished_store=unfinished,
        transcribe=lambda *_args: (True, "text"),
        keep_dir="",
    )

    assert dialog is not None
    try:
        assert dialog._keep_dir == archive
        recording = unfinished.find(state.recording_id)
        assert recording.path.read_bytes() == b"RIFF-last"
        assert not last.audio_path.exists()
        assert dialog.reveal_button.isEnabled()

        dialog.keep_button.click()
        assert archive.read_bytes() == b"not a directory"
        assert recording.path.read_bytes() == b"RIFF-last"
        assert "Not moved" in dialog.status_label.text()
    finally:
        dialog.close()


def test_the_last_recordings_language_goes_with_it_into_the_list(app, stores, tmp_path):
    """Owner decision 2026-10-17: a retry uses the language the recording was
    made in. The managed slot is the only place that language is stored
    after a crash, so the copy into the list must carry it."""
    last, _history, unfinished = stores
    last.save_recording(b"RIFF-german", keep_after_success=False, language_mode="de")
    last.mark_failed("network")
    _offer(stores, tmp_path).close()
    # A state without a language (an earlier version's) is kept as unknown.
    last.save_recording(b"RIFF-older", keep_after_success=False)
    last.mark_failed("network")
    _offer(stores, tmp_path).close()

    languages = {
        item.path.read_bytes(): item.language_mode
        for item in unfinished.list_recordings()
    }

    assert languages == {b"RIFF-german": "de", b"RIFF-older": ""}


@pytest.mark.parametrize("conflicting_copy", [False, True])
def test_a_slot_that_cannot_be_marked_is_not_copied_twice(
    app, stores, tmp_path, monkeypatch, conflicting_copy
):
    last, _history, unfinished = stores
    state = last.save_recording(b"RIFF-last", keep_after_success=False)
    last.mark_failed("network")
    if conflicting_copy:
        _keep(unfinished, state.recording_id, b"RIFF-other")

    def _refuse(**_kwargs):
        raise OSError("locked")

    monkeypatch.setattr(last, "mark_completed", _refuse)

    _offer(stores, tmp_path).close()
    _offer(stores, tmp_path).close()

    assert sorted(item.path.read_bytes() for item in unfinished.list_recordings()) == (
        [b"RIFF-last", b"RIFF-other"] if conflicting_copy else [b"RIFF-last"]
    )


@pytest.mark.parametrize("existing_copy", ["matching", "changed", "unreadable"])
def test_startup_verifies_the_recovery_copy_before_releasing_the_slot(
    app, stores, tmp_path, monkeypatch, existing_copy
):
    last, _history, unfinished = stores
    audio = b"RIFF-last"
    existing_audio = audio if existing_copy == "matching" else b"RIFF-other"
    state = last.save_recording(audio, keep_after_success=False, language_mode="de")
    existing = _keep(unfinished, state.recording_id, existing_audio)
    original_open = Path.open

    def open_or_locked(path, *args, **kwargs):
        if path == existing.path:
            raise PermissionError("The recording is temporarily locked")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as locked:
        if existing_copy == "unreadable":
            locked.setattr(Path, "open", open_or_locked)
        dialog = _offer(stores, tmp_path)

    try:
        assert dialog is not None
        assert not last.audio_path.exists()
        assert existing.path.read_bytes() == existing_audio
        copies = unfinished.list_recordings()
        assert dialog.table.rowCount() == len(copies)
        if existing_copy == "matching":
            assert [recording.path for recording in copies] == [existing.path]
        else:
            [recovered] = [recording for recording in copies if recording != existing]
            assert recovered.recording_id != existing.recording_id
            assert recovered.path.read_bytes() == audio
            assert recovered.language_mode == "de"
    finally:
        if dialog is not None:
            dialog.close()


def test_a_recording_already_in_history_is_not_offered(app, stores, tmp_path):
    """Its transcript exists: the leftover file is deleted, unless the
    transcript has a gap, whose recording is kept on purpose."""
    _last, history, unfinished = stores
    done = _keep(unfinished, "done1")
    gap = _keep(unfinished, "gap1")
    history.add_entry(_history_entry("all there", "done1"), max_items=20)
    history.add_entry(
        _history_entry("half [no text returned for 0:10-0:20] there", "gap1"),
        max_items=20,
    )

    dialog = _offer(stores, tmp_path)

    assert dialog is None
    assert not done.path.exists()
    assert gap.path.exists()


def test_history_id_shared_by_two_recordings_leaves_both_rows_independent(
    app, stores, tmp_path, monkeypatch
):
    _last, history, unfinished = stores
    first = _keep(unfinished, "shared", b"RIFF-first")
    second_path = unfinished.directory / "unfinished_20261009_211500_shared.wav"
    second_path.write_bytes(b"RIFF-second")
    history.save(
        [_history_entry("The ID alone cannot distinguish the audio", "shared")]
    )
    dialog = _offer(stores, tmp_path)
    assert dialog is not None
    try:
        assert dialog.table.rowCount() == 2
        assert first.path.read_bytes() == b"RIFF-first"
        assert second_path.read_bytes() == b"RIFF-second"

        monkeypatch.setattr(dialog, "_confirm_delete", lambda *_args: True)
        dialog.table.selectRow(0)
        dialog.delete_button.click()
        assert not first.path.exists()
        assert second_path.read_bytes() == b"RIFF-second"
        assert dialog.table.item(0, 3).text() == "Deleted"
        assert dialog.table.item(1, 3).text() == "Not transcribed"
        dialog.table.selectRow(1)
        assert dialog.transcribe_selected_button.isEnabled()
    finally:
        dialog.close()


@pytest.mark.parametrize("archive_status", ["different", "unreadable"])
def test_second_start_preserves_the_other_wav_when_history_links_an_archive(
    app, stores, tmp_path, monkeypatch, archive_status
):
    _last, history, unfinished = stores
    original = _keep(unfinished, "shared", b"RIFF-original")
    other_path = unfinished.directory / "unfinished_20261009_211500_shared.wav"
    other_path.write_bytes(b"RIFF-unrelated")
    archive = tmp_path / "recording_20261008_211500_000000.wav"
    archive.write_bytes(b"RIFF-original")
    entry = _history_entry("Original recording", "shared")
    entry.source_audio_path = str(archive)
    history.save([entry])

    first = _offer(stores, tmp_path)
    assert first is not None
    try:
        assert first.table.rowCount() == 2
        monkeypatch.setattr(first, "_confirm_delete", lambda *_args: True)
        first.table.selectRow(0)
        first.delete_button.click()
        assert not original.path.exists()
    finally:
        first.close()

    if archive_status == "unreadable":
        original_open = Path.open

        def refuse_archive(path, *args, **kwargs):
            if path == archive:
                raise PermissionError("The archived recording is temporarily locked")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", refuse_archive)

    second = _offer(stores, tmp_path)
    try:
        assert second is not None
        [other] = second._recordings
        assert other.path == other_path
        assert other.id_conflict
        assert other.path.read_bytes() == b"RIFF-unrelated"
        second.table.selectRow(0)
        assert second.transcribe_selected_button.isEnabled()
        assert second.delete_button.isEnabled()
    finally:
        if second is not None:
            second.close()


def test_startup_keeps_managed_audio_when_history_links_different_audio_under_its_id(
    app, stores, tmp_path
):
    last, history, unfinished = stores
    state = last.save_recording(b"RIFF-unrelated", keep_after_success=False)
    archive = tmp_path / "recording_20261008_211500_000000.wav"
    archive.write_bytes(b"RIFF-original")
    entry = _history_entry("Original recording", state.recording_id)
    entry.source_audio_path = str(archive)
    history.save([entry])

    dialog = _offer(stores, tmp_path)
    try:
        assert dialog is not None
        [offered] = dialog._recordings
        assert offered.path.parent == unfinished.directory
        assert offered.path.read_bytes() == b"RIFF-unrelated"
    finally:
        if dialog is not None:
            dialog.close()


def test_a_file_a_history_entry_points_at_is_not_deleted(app, stores, tmp_path):
    """A transcribed recording whose move to the recordings folder failed
    stays in the unfinished folder with its entry pointing at it; the next
    start must not delete the audio that entry links to."""
    import os

    _last, history, unfinished = stores
    linked = _keep(unfinished, "linked1")
    entry = TranscriptHistoryEntry.new(
        text="all there",
        engine="local",
        model="small",
        mode="import",
        source_recording_id="linked1",
        source_audio_path=os.path.abspath(linked.path),
    )
    history.add_entry(entry, max_items=20)

    assert _offer(stores, tmp_path) is None
    assert linked.path.exists()


def test_partial_history_keeps_linked_audio_out_of_the_startup_notice(
    app, stores, tmp_path
):
    _last, history, unfinished = stores
    linked = _keep(unfinished, "linked1")
    matched = _keep(unfinished, "matched1")
    pending = _keep(unfinished, "pending1")
    linked_entry = _history_entry("Partial transcript with retained audio", "linked1")
    linked_entry.source_audio_path = str(linked.path)
    history.save([linked_entry, _history_entry("Already transcribed", "matched1")])
    intact = json.loads(history.path.read_text(encoding="utf-8"))
    history.path.write_text(json.dumps([*intact, {"text": None}]), encoding="utf-8")

    dialog = _offer(stores, tmp_path)

    assert dialog is not None
    assert dialog._recordings == [matched, pending]
    assert linked.path.exists()
    assert matched.path.exists()
    dialog.close()


def test_locked_history_backup_protects_linked_audio_without_cleaning_up_by_id(
    app, stores, tmp_path, files_no_read_gets_past
):
    _last, history, unfinished = stores
    linked = _keep(unfinished, "linked1")
    matched = _keep(unfinished, "matched1")
    linked_entry = _history_entry("Transcript with retained audio", "linked1")
    linked_entry.source_audio_path = str(linked.path)
    history.save([linked_entry, _history_entry("Already transcribed", "matched1")])
    original_history = history.path.read_bytes()

    with files_no_read_gets_past(history.path):
        dialog = _offer(stores, tmp_path)

    assert dialog is not None
    try:
        assert dialog._recordings == [matched]
        assert linked.path.exists()
        assert matched.path.exists()
        assert history.path.read_bytes() == original_history
    finally:
        dialog.close()


@pytest.mark.parametrize("operation", ["delete", "move"])
def test_notice_rechecks_history_before_changing_a_recording(
    app, stores, tmp_path, monkeypatch, files_no_read_gets_past, operation
):
    _last, history, unfinished = stores
    linked = _keep(unfinished, "newer")
    entry = _history_entry("The newer transcript retained its audio", "newer")
    entry.source_audio_path = str(linked.path)
    history.save([entry])
    history.path.with_name(f"{history.path.name}.bak").write_text(
        "[]", encoding="utf-8"
    )
    with files_no_read_gets_past(history.path):
        dialog = _offer(stores, tmp_path)

    assert dialog is not None
    try:
        assert dialog._recordings == [linked]
        dialog.table.selectRow(0)
        monkeypatch.setattr(dialog, "_confirm_delete", lambda *_args: True)
        button = dialog.delete_button if operation == "delete" else dialog.keep_button
        button.click()

        assert linked.path.read_bytes() == b"RIFF"
        assert "linked" in dialog.status_label.text().lower()
        assert dialog.reveal_button.isEnabled()
    finally:
        dialog.close()


@pytest.fixture
def aliased_recordings(stores, tmp_path):
    last, history, unfinished = stores
    recording = _keep(unfinished, "pending")
    alias = tmp_path / "aliased"
    create_directory_alias(alias, unfinished.directory)
    return (last, history, UnfinishedRecordingStore(alias)), recording


def test_startup_preserves_audio_linked_through_a_directory_alias(
    app, aliased_recordings, tmp_path
):
    stores, recording = aliased_recordings
    _last, history, _unfinished = stores
    entry = _history_entry("A language fallback retained audio", recording.recording_id)
    entry.source_audio_path = str(recording.path)
    history.save([entry])

    assert _offer(stores, tmp_path) is None
    assert recording.path.read_bytes() == b"RIFF"


@pytest.mark.parametrize("operation", ["delete", "move"])
def test_notice_retires_a_row_linked_through_a_directory_alias(
    app, aliased_recordings, tmp_path, monkeypatch, operation
):
    stores, recording = aliased_recordings
    _last, history, _unfinished = stores
    dialog = _offer(stores, tmp_path)
    assert dialog is not None
    try:
        entry = _history_entry("Imported after the dialog opened", "")
        entry.source_audio_path = str(recording.path)
        history.save([entry])
        dialog.table.selectRow(0)
        monkeypatch.setattr(dialog, "_confirm_delete", lambda *_args: True)
        button = dialog.delete_button if operation == "delete" else dialog.keep_button
        button.click()

        assert recording.path.read_bytes() == b"RIFF"
        assert "linked" in dialog.table.item(0, 3).text().lower()
        assert not dialog.transcribe_all_button.isEnabled()
        assert dialog.reveal_button.isEnabled()
    finally:
        dialog.close()


def test_startup_leaves_audio_when_its_identity_cannot_be_checked(
    app, stores, tmp_path, monkeypatch
):
    _last, history, unfinished = stores
    recording = _keep(unfinished, "pending")
    history.save(
        [_history_entry("A matching ID is only a hint", recording.recording_id)]
    )
    resolve = Path.resolve

    def _resolve(path, *args, **kwargs):
        if path == recording.path:
            raise PermissionError("The original path is temporarily unavailable")
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _resolve)
    dialog = _offer(stores, tmp_path)
    assert dialog is not None
    try:
        assert recording.path.read_bytes() == b"RIFF"
        assert dialog.reveal_button.isEnabled()
    finally:
        dialog.close()


def test_notice_leaves_audio_in_place_with_partial_history_then_allows_retry(
    app, stores, tmp_path
):
    _last, history, unfinished = stores
    recording = _keep(unfinished, "pending")
    history.save([_history_entry("A different recording", "elsewhere")])
    intact = history.path.read_text(encoding="utf-8")
    history.path.write_text(
        json.dumps([*json.loads(intact), {"text": None}]), encoding="utf-8"
    )
    dialog = _offer(stores, tmp_path)

    assert dialog is not None
    try:
        dialog.keep_button.click()
        assert recording.path.read_bytes() == b"RIFF"
        assert "history" in dialog.status_label.text().lower()
        assert dialog.reveal_button.isEnabled()

        history.path.write_text(intact, encoding="utf-8")
        dialog.keep_button.click()
        assert not recording.path.exists()
        assert (tmp_path / "recordings" / recording.path.name).read_bytes() == b"RIFF"
    finally:
        dialog.close()


def test_locked_history_backup_keeps_a_gap_recording_in_the_managed_slot(
    app, stores, tmp_path, files_no_read_gets_past
):
    last, history, unfinished = stores
    state = last.save_recording(b"RIFF-last", keep_after_success=False)
    last.mark_failed("Could not keep a separate copy of the recording")
    history.save(
        [
            _history_entry(
                "Text before [no text returned for 0:10-0:20] and after",
                state.recording_id,
            )
        ]
    )

    with files_no_read_gets_past(history.path):
        dialog = _offer(stores, tmp_path)

    if dialog is not None:
        dialog.close()
    assert dialog is None
    assert last.has_recoverable_recording()
    assert last.audio_path.read_bytes() == b"RIFF-last"
    assert unfinished.list_recordings() == []


def test_nothing_unfinished_shows_nothing(app, stores, tmp_path):
    assert _offer(stores, tmp_path) is None


def _dialog(
    tmp_path,
    unfinished,
    *,
    transcribe=None,
    reveal=None,
    confirm=None,
    language_note=None,
):
    return UnfinishedRecordingsDialog(
        recordings=unfinished.list_recordings(),
        store=unfinished,
        transcribe=transcribe or (lambda _recording, _progress: (True, "text")),
        keep_dir=tmp_path / "recordings",
        reveal=reveal or (lambda _paths: True),
        confirm_delete=confirm or (lambda _parent, _count: True),
        language_note=language_note,
    )


@pytest.mark.pixel_exact
def test_resizing_a_recovery_column_never_covers_the_only_row(app, stores, tmp_path):
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    dialog = _dialog(tmp_path, unfinished)
    dialog.show()
    app.processEvents()
    table = dialog.table
    header = table.horizontalHeader()
    assert header.sectionsMovable()
    original = header.sectionSize(0)
    header.resizeSection(0, table.width() + 40)
    QtTest.QTest.qWait(50)
    assert table.horizontalScrollBar().isVisible()
    assert table.viewport().height() >= table.rowHeight(0)
    header.resizeSection(0, original)
    QtTest.QTest.qWait(50)
    assert not table.horizontalScrollBar().isVisible()
    assert table.viewport().height() == table.rowHeight(0)
    dialog.close()


def test_show_in_folder_selects_the_chosen_files_and_keeps_the_notice_open(
    app, stores, tmp_path
):
    """The owner listens to the files before deciding."""
    _last, _history, unfinished = stores
    first = _keep(unfinished, "a1", stamp="2026-10-08T10:00:00")
    second = _keep(unfinished, "b2", stamp="2026-10-08T11:00:00")
    _keep(unfinished, "c3", stamp="2026-10-08T12:00:00")
    revealed = []
    dialog = _dialog(tmp_path, unfinished, reveal=lambda paths: revealed.append(paths))
    dialog.show()

    dialog.table.selectRow(0)
    dialog.table.setRangeSelected(
        QtWidgets.QTableWidgetSelectionRange(1, 0, 1, 3), True
    )
    dialog.reveal_button.click()

    assert revealed == [[first.path, second.path]]
    assert dialog.isVisible()
    dialog.table.clearSelection()
    dialog.reveal_button.click()
    assert len(revealed[-1]) == 3, "with nothing selected, all are revealed"
    dialog.close()


def test_transcribe_all_reports_each_row_and_keeps_a_failure_actionable(
    app, stores, tmp_path
):
    _last, _history, unfinished = stores
    _keep(unfinished, "ok1", stamp="2026-10-08T10:00:00")
    _keep(unfinished, "bad2", stamp="2026-10-08T11:00:00")
    seen = []

    def _transcribe(recording, _progress):
        seen.append(recording.recording_id)
        if recording.recording_id == "bad2":
            return False, "provider down"
        return True, "hello"

    dialog = _dialog(tmp_path, unfinished, transcribe=_transcribe)
    dialog.show()

    dialog.transcribe_all_button.click()
    _wait_until(app, lambda: dialog.transcribe_all_button.isEnabled())

    assert seen == ["ok1", "bad2"]
    status = [dialog.table.item(row, 3).text() for row in range(2)]
    assert status == ["Transcribed, in History", "Failed: provider down"]
    assert "1 failed" in dialog.status_label.text()
    dialog.table.selectRow(1)
    assert dialog.transcribe_selected_button.isEnabled()
    dialog.table.selectRow(0)
    assert not dialog.transcribe_selected_button.isEnabled()
    dialog.close()


def test_recovery_reports_the_whole_batch_to_quit(app, stores, tmp_path, monkeypatch):
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    _keep(unfinished, "b2")
    workers = []

    class DeferredThread:
        def __init__(self, *, target, **_kwargs):
            self._target = target

        def start(self):
            workers.append(self._target)

    monkeypatch.setattr(
        "stt_app.unfinished_recordings_dialog.threading.Thread", DeferredThread
    )
    observed = []

    def transcribe(_recording, _progress):
        observed.append(dialog.pending_transcriptions)
        return len(observed) == 1, "transcript or error"

    dialog = _offer(stores, tmp_path, transcribe=transcribe)
    try:
        assert dialog.pending_transcriptions == 0
        dialog.transcribe_all_button.click()
        assert dialog.pending_transcriptions == 2

        # Closing the window must not untrack its unfinished work.
        dialog.close()
        assert dialog.pending_transcriptions == 2
        workers[0]()

        assert observed == [2, 1]
        assert dialog.pending_transcriptions == 0
        assert dialog.failed_transcriptions == 1
        assert len(unfinished.list_recordings()) == 2
    finally:
        dialog.close()


def test_a_row_says_which_language_ran_when_the_recorded_one_was_not_offered(
    app, stores, tmp_path
):
    """The Retry after a restart falls back to the selected language where the
    engine does not offer the recorded one (`transcribe_unfinished_recording`);
    the row says so, since the transcript is in History and the user judges it
    by the language it was made in."""
    _last, _history, unfinished = stores
    _keep(unfinished, "a1", stamp="2026-10-08T10:00:00")
    _keep(unfinished, "b2", stamp="2026-10-08T11:00:00")
    notes = {"a1": ("English", "Auto"), "b2": None}
    dialog = _dialog(
        tmp_path,
        unfinished,
        language_note=lambda recording: notes[recording.recording_id],
    )
    dialog.show()

    dialog.transcribe_all_button.click()
    _wait_until(app, lambda: "into History and listed" in dialog.status_label.text())

    cells = [dialog.table.item(row, 3) for row in range(2)]
    assert [cell.text() for cell in cells] == [
        "English in History (Auto unavailable for this model)",
        "Transcribed, in History",
    ]
    assert cells[0].toolTip().startswith(cells[0].text())
    assert "recording is kept" in cells[0].toolTip()
    assert cells[1].toolTip() == cells[1].text()
    dialog.close()


def test_the_longest_row_text_fits_the_status_column(app, stores, tmp_path):
    """The row is one line, elided on the right: a language label long enough
    to push "unavailable for this model" out of the column would hide the
    very words that tell why the language is another."""
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    longest = max(LANGUAGE_MODE_LABELS.values(), key=len)
    dialog = _dialog(
        tmp_path, unfinished, language_note=lambda _recording: (longest, longest)
    )
    dialog.show()

    dialog.transcribe_all_button.click()
    _wait_until(app, lambda: "into History and listed" in dialog.status_label.text())

    cell = dialog.table.item(0, 3)
    table = dialog.table
    # A cell's text keeps this margin on both sides (Qt's item text layout).
    margin = table.style().pixelMetric(QtWidgets.QStyle.PM_FocusFrameHMargin) + 1
    needed = table.fontMetrics().horizontalAdvance(cell.text()) + 2 * margin
    assert needed <= table.columnWidth(3), (cell.text(), needed)
    dialog.close()


def test_a_failing_language_note_does_not_fail_the_transcription(
    app, stores, tmp_path, caplog
):
    """The note only describes the transcription; when it cannot be worked out
    the recording is still transcribed, and the failure is in the log. Asked
    inside the transcription's own `try`, its exception became the row's
    failure and the audio was never sent."""
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    transcribed = []

    def _transcribe(recording, _progress):
        transcribed.append(recording.recording_id)
        return True, "hello"

    def _broken_note(_recording):
        raise RuntimeError("settings unreadable")

    dialog = _dialog(
        tmp_path, unfinished, transcribe=_transcribe, language_note=_broken_note
    )
    dialog.show()

    dialog.transcribe_all_button.click()
    _wait_until(app, lambda: "into History and listed" in dialog.status_label.text())

    assert transcribed == ["a1"]
    assert dialog.table.item(0, 3).text() == "Transcribed, in History"
    assert "settings unreadable" in caplog.text
    dialog.close()


def test_the_startup_offer_hands_the_language_note_to_its_notice(app, stores, tmp_path):
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    dialog = _offer(
        stores, tmp_path, language_note=lambda _recording: ("German", "Auto")
    )

    dialog.transcribe_all_button.click()
    _wait_until(app, lambda: "into History and listed" in dialog.status_label.text())

    assert dialog.table.item(0, 3).text() == (
        "German in History (Auto unavailable for this model)"
    )
    dialog.close()


def test_delete_asks_first_and_deletes_only_the_selection(app, stores, tmp_path):
    _last, _history, unfinished = stores
    first = _keep(unfinished, "a1", stamp="2026-10-08T10:00:00")
    second = _keep(unfinished, "b2", stamp="2026-10-08T11:00:00")
    answers = [False, True]
    asked = []

    def _confirm(_parent, count):
        asked.append(count)
        return answers.pop(0)

    dialog = _dialog(tmp_path, unfinished, confirm=_confirm)
    dialog.table.selectRow(0)

    dialog.delete_button.click()
    assert first.path.exists(), "deleted although the user said no"
    dialog.delete_button.click()

    assert asked == [1, 1]
    assert not first.path.exists()
    assert second.path.exists()
    assert dialog.table.item(0, 3).text() == "Deleted"
    dialog.close()


def test_keep_files_moves_the_rest_to_the_recordings_folder(app, stores, tmp_path):
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    dialog = _dialog(tmp_path, unfinished)
    dialog.show()

    dialog.keep_button.click()

    assert not dialog.isVisible()
    assert unfinished.list_recordings() == []
    assert [path.name for path in (tmp_path / "recordings").iterdir()] == [
        "unfinished_20261008_211500_a1.wav"
    ]


def test_a_failed_move_keeps_the_notice_open_and_says_why(
    app, stores, tmp_path, monkeypatch
):
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    dialog = _dialog(tmp_path, unfinished)
    dialog.show()

    def _refuse(_recording, _directory):
        raise PermissionError("access denied")

    monkeypatch.setattr(unfinished, "move_to", _refuse)
    dialog.keep_button.click()

    assert dialog.isVisible()
    assert "access denied" in dialog.status_label.text()
    dialog.close()


def test_the_notice_keeps_one_size_while_rows_change(app, stores, tmp_path):
    _last, _history, unfinished = stores
    for index in range(9):
        _keep(unfinished, f"r{index}", stamp=f"2026-10-08T10:0{index}:00")
    dialog = _dialog(
        tmp_path,
        unfinished,
        transcribe=lambda _recording, _progress: (False, "x" * 300),
    )
    dialog.show()
    app.processEvents()
    size = dialog.size()
    keep_geometry = dialog.keep_button.geometry()

    dialog.transcribe_all_button.click()
    _wait_until(app, lambda: dialog.transcribe_all_button.isEnabled())
    dialog.show_problem("A very long problem. " * 6)
    app.processEvents()

    assert dialog.size() == size
    assert dialog.keep_button.geometry() == keep_geometry
    dialog.close()


def test_a_partial_streaming_transcript_does_not_count_as_transcribed(
    app, stores, tmp_path
):
    """A dying stream writes what it heard so far to history under the
    recording's id and keeps the whole audio for Retry. That entry is not the
    transcript: the review of 3ee1e23 measured the kept file deleted unseen."""
    _last, history, unfinished = stores
    kept = _keep(unfinished, "stream1")
    history.add_entry(
        TranscriptHistoryEntry.new(
            text="the first thirty seconds",
            engine="assemblyai",
            model="universal",
            mode="streaming",
            source_recording_id="stream1",
        ),
        max_items=20,
    )

    dialog = _offer(stores, tmp_path)

    assert dialog is not None and dialog.table.rowCount() == 1
    assert kept.path.exists()
    dialog.close()


def test_the_last_recording_of_a_dying_stream_is_offered(app, stores, tmp_path):
    last, history, unfinished = stores
    state = last.save_recording(b"RIFF-whole", keep_after_success=False)
    last.mark_failed("socket closed")
    history.add_entry(
        TranscriptHistoryEntry.new(
            text="the first thirty seconds",
            engine="assemblyai",
            model="universal",
            mode="streaming",
            source_recording_id=state.recording_id,
        ),
        max_items=20,
    )

    dialog = _offer(stores, tmp_path)

    assert dialog is not None
    assert unfinished.find(state.recording_id).path.read_bytes() == b"RIFF-whole"
    dialog.close()


def test_with_nothing_left_the_closing_button_no_longer_promises_to_ask(
    app, stores, tmp_path
):
    _last, _history, unfinished = stores
    _keep(unfinished, "a1")
    dialog = _dialog(tmp_path, unfinished)
    dialog.show()
    app.processEvents()
    geometry = dialog.later_button.geometry()

    dialog.table.selectRow(0)
    dialog.delete_button.click()
    app.processEvents()

    assert dialog.later_button.text() == "Close"
    assert dialog.later_button.geometry() == geometry
    dialog.close()


def test_the_destination_of_keep_files_is_on_screen_before_the_click(
    app, stores, tmp_path
):
    _last, _history, unfinished = stores
    _keep(unfinished, "a1", stamp="2026-10-08T10:00:00")
    dialog = _dialog(tmp_path, unfinished)
    dialog.show()
    app.processEvents()

    label = dialog.keep_folder_label
    folder = str(tmp_path / "recordings")
    assert label.isVisible()
    assert folder in label.text()
    assert folder in label.toolTip()
    assert label.textInteractionFlags() & QtCore.Qt.TextSelectableByMouse
    assert label.height() > 0
    dialog.close()


@pytest.mark.parametrize("blocked", ["slot", "recovery"])
def test_one_unreadable_audio_file_leaves_other_recovery_actions_available(
    app, stores, tmp_path, monkeypatch, blocked
):
    last, _history, unfinished = stores
    _keep(unfinished, "readable")
    if blocked == "slot":
        last.save_recording(b"RIFF-locked", keep_after_success=False)
        path = last.audio_path
    else:
        path = _keep(unfinished, "blocked", audio=b"RIFF-locked").path
    is_file = Path.is_file

    def inaccessible(file):
        if file == path:
            raise PermissionError("access denied")
        return is_file(file)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "is_file", inaccessible)
        dialog = _offer(stores, tmp_path)
        assert dialog is not None
        assert dialog.table.rowCount() == 1
        assert "access denied" in dialog.status_label.text()
        dialog.close()
    assert path.read_bytes() == b"RIFF-locked"


@pytest.mark.pixel_exact
@pytest.mark.parametrize("size", [9.0, 11.25, 13.5])
def test_one_unfinished_recording_can_be_discarded_without_selecting_it(
    app, stores, tmp_path, size
):
    font = app.font()
    font.setPointSizeF(size)
    original_font = app.font()
    dialog = None
    try:
        app.setFont(font)
        _last, _history, unfinished = stores
        recording = _keep(unfinished, "only")
        decisions = iter((False, True))
        dialog = _dialog(
            tmp_path, unfinished, confirm=lambda _parent, _n: next(decisions)
        )
        dialog.show()
        app.processEvents()
        dialog.table.clearSelection()
        assert dialog.delete_button.isEnabled()
        assert dialog.delete_button.text() == "Discard recording..."
        assert not dialog.transcribe_selected_button.isVisible()
        assert dialog.keep_button.text() == "Keep without asking again"
        assert dialog.table.viewport().height() <= dialog.table.rowHeight(0) + 2
        table = dialog.table
        # The Windows item delegate needs padding in addition to the value.
        for column in range(3):
            text = table.item(0, column).text()
            # Windows 11 indents the first painted glyph by 9 px. Match
            # that on both sides and allow a pixel for the grid line.
            needed = table.fontMetrics().horizontalAdvance(text) + 19
            assert table.columnWidth(column) >= needed, (column, text, needed)

        for button in dialog.findChildren(QtWidgets.QPushButton):
            if button.isVisible():
                assert button.width() >= button.minimumSizeHint().width()
                assert dialog.rect().contains(button.geometry())
        dialog.delete_button.click()
        assert recording.path.exists()
        dialog.delete_button.click()
        assert not recording.path.exists()
        assert dialog.later_button.text() == "Close"
        assert not dialog.delete_button.isEnabled()
    finally:
        if dialog is not None:
            dialog.close()
        app.setFont(original_font)


def test_startup_asking_later_and_keeping_are_distinct(app, stores, tmp_path):
    _last, _history, unfinished = stores
    recording = _keep(unfinished, "only")
    dialog = _dialog(tmp_path, unfinished)
    dialog.later_button.click()
    assert recording.path.exists()
    dialog = _dialog(tmp_path, unfinished)
    dialog.keep_button.click()
    assert not unfinished.list_recordings()
    assert (tmp_path / "recordings" / recording.path.name).read_bytes() == b"RIFF"
