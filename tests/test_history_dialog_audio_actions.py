from __future__ import annotations

import gc
import json
import threading
import time
import weakref
from contextlib import nullcontext
from pathlib import Path

import pytest
from conftest import make_controller
from PySide6 import QtCore, QtWidgets

from stt_app import clipboard_copy, persistence
from stt_app import history_dialog as history_dialog_module
from stt_app.history_dialog import HistoryDialog
from stt_app.last_recording_store import LastRecordingStore
from stt_app.retranscribe_dialog import RetranscribeDialog
from stt_app.settings_dialog_helpers import (
    LOCAL_MODEL_LABELS,
    local_model_short_label,
    model_choices_for_engine,
)
from stt_app.settings_store import AppSettings, SettingsStore
from stt_app.transcript_history import (
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
    unsaved_transcript_failure,
)

_GROQ_CHOICES = model_choices_for_engine("groq")


class _FakeController:
    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self.calls: list[tuple[str, AppSettings]] = []

    def transcribe_audio_file(
        self,
        path,
        settings_override=None,
        progress_callback=None,
    ):
        self.calls.append((str(path), settings_override))
        return True, "retranscribed text"


@pytest.fixture(autouse=True)
def _close_top_level_windows_after_test():
    yield
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    for widget in list(app.topLevelWidgets()):
        widget.close()
        widget.deleteLater()
    app.processEvents()


def _entry(**kwargs) -> TranscriptHistoryEntry:
    return TranscriptHistoryEntry.new(
        text=kwargs.pop("text", "hallo welt"),
        engine=kwargs.pop("engine", "local"),
        model=kwargs.pop("model", "large-v3"),
        mode=kwargs.pop("mode", "batch"),
        **kwargs,
    )


def _make_dialog(tmp_path, entries, *, controller=None, recordings_dir=""):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(list(entries))
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(
        AppSettings(history_max_items=20, recordings_dir=str(recordings_dir))
    )
    return HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
        controller=controller,
    )


@pytest.mark.parametrize("failure", ["partial", "unreadable", "during confirmation"])
def test_history_import_preflights_before_persisting_unlimited(
    tmp_path, monkeypatch, files_no_read_gets_past, failure
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    history_store.save([_entry(text="existing")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=1))
    dialog = HistoryDialog(history_store, settings_store)
    import_path = tmp_path / "import.json"
    import_path.write_text('[{"text": "incoming"}]', encoding="utf-8")
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *_args: (str(import_path), ""),
    )
    warnings = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        lambda _parent, title, text: warnings.append((title, text)),
    )
    backup = persistence.backup_path(history_store.path)
    backup_bytes = backup.read_bytes()
    primary = history_store.path.read_bytes()
    partial = json.dumps([*json.loads(primary), {"text": None}]).encode("utf-8")
    settings_bytes = settings_store.path.read_bytes()
    prompts = []

    def confirm(**_kwargs):
        prompts.append(True)
        if failure == "during confirmation":
            history_store.path.write_bytes(partial)
        return "unlimited"

    monkeypatch.setattr(dialog, "_prompt_import_overflow", confirm)
    if failure == "partial":
        history_store.path.write_bytes(partial)
    blocked = (
        files_no_read_gets_past(history_store.path)
        if failure == "unreadable"
        else nullcontext()
    )

    with blocked:
        dialog._import_history()

    assert prompts == ([True] if failure == "during confirmation" else [])
    assert [title for title, _text in warnings] == ["Import failed"]
    reason = "could not be read" if failure == "unreadable" else "partially damaged"
    assert reason in warnings[0][1]
    assert settings_store.path.read_bytes() == settings_bytes
    assert dialog._max_items_spin.value() == 1
    assert history_store.path.read_bytes() == (
        primary if failure == "unreadable" else partial
    )
    assert backup.read_bytes() == backup_bytes
    _ = app


def test_history_import_reports_saved_unlimited_limit_when_history_write_fails(
    tmp_path, monkeypatch
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    history_store.save([_entry(text="existing")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=1))
    dialog = HistoryDialog(history_store, settings_store)
    import_path = tmp_path / "import.json"
    import_path.write_text('[{"text": "incoming"}]', encoding="utf-8")
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *_args: (str(import_path), ""),
    )
    monkeypatch.setattr(
        dialog, "_prompt_import_overflow", lambda **_kwargs: "unlimited"
    )
    warnings = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        lambda _parent, title, text: warnings.append((title, text)),
    )
    write = persistence.atomic_write_text

    def fail_history_write(path, *args, **kwargs):
        if path == history_store.path:
            raise PermissionError("history write blocked")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(persistence, "atomic_write_text", fail_history_write)

    dialog._import_history()

    assert settings_store.load().history_max_items == 0
    assert dialog._max_items_spin.value() == 0
    assert [entry.text for entry in history_store.load()] == ["existing"]
    assert [title for title, _text in warnings] == ["Import failed"]
    assert "history write blocked" in warnings[0][1]
    assert "The history limit was saved as unlimited." in warnings[0][1]
    _ = app


def test_audio_actions_are_enabled_for_an_entry_with_retained_audio(tmp_path):
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    controller = _FakeController(AppSettings())

    dialog = _make_dialog(
        tmp_path,
        [_entry(source_audio_path=str(audio))],
        controller=controller,
    )

    assert dialog._show_audio_button.isEnabled()
    assert dialog._retranscribe_button.isEnabled()


def test_history_retranscribe_does_not_send_a_replacement_for_the_selected_recording(
    monkeypatch, tmp_path
):
    recording_store = LastRecordingStore(
        audio_path=tmp_path / "last_recording.wav",
        state_path=tmp_path / "last_recording.json",
    )
    first = recording_store.save_recording(b"RIFF-first", keep_after_success=True)
    assert recording_store.mark_completed(expected_recording_id=first.recording_id)
    controller, _app = make_controller(last_recording_store=recording_store)
    dialog = _make_dialog(
        tmp_path,
        [_entry(source_recording_id=first.recording_id)],
        controller=controller,
    )
    dialog._last_recording_store = recording_store
    dialog._on_selection_changed()
    assert dialog._retranscribe_button.isEnabled()
    provider_calls = []
    results = []

    def transcribe(_audio_source, *_args):
        provider_calls.append(True)
        return "transcribed"

    monkeypatch.setattr(controller, "_transcribe_import_worker", transcribe)

    def start_after_new_recording(retranscribe):
        # The hotkey replaces the managed file while the options dialog is open.
        assert controller._persist_last_recording_audio(b"RIFF-second", "en")
        results.append(
            retranscribe._transcribe(
                str(retranscribe._audio_path), retranscribe.build_settings(), None
            )
        )
        return 0

    monkeypatch.setattr(RetranscribeDialog, "exec", start_after_new_recording)
    try:
        dialog._retranscribe_selected()
        assert len(provider_calls) == 0
        (result,) = results
        assert result[0] is False
        assert "selected recording was replaced or removed" in result[1]
        assert (
            controller._last_persisted_recording_id
            == recording_store.load().recording_id
        )
        assert recording_store.load().status == "captured"
    finally:
        controller.shutdown()


def test_audio_actions_are_disabled_when_the_recording_is_gone(tmp_path):
    controller = _FakeController(AppSettings())

    dialog = _make_dialog(
        tmp_path,
        [_entry(source_audio_path=str(tmp_path / "deleted.wav"))],
        controller=controller,
    )

    assert not dialog._show_audio_button.isEnabled()
    assert not dialog._retranscribe_button.isEnabled()


def test_retranscribe_stays_disabled_without_a_controller(tmp_path):
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")

    dialog = _make_dialog(tmp_path, [_entry(source_audio_path=str(audio))])

    # Revealing the file needs no transcription lane, retranscribing does.
    assert dialog._show_audio_button.isEnabled()
    assert not dialog._retranscribe_button.isEnabled()


def test_selecting_multiple_entries_disables_the_single_audio_actions(tmp_path):
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    controller = _FakeController(AppSettings())
    dialog = _make_dialog(
        tmp_path,
        [
            _entry(text="one", source_audio_path=str(audio)),
            _entry(text="two", source_audio_path=str(audio)),
        ],
        controller=controller,
    )

    dialog._select_rows([0, 1])
    dialog._on_selection_changed()

    assert not dialog._show_audio_button.isEnabled()
    assert not dialog._retranscribe_button.isEnabled()


def test_ctrl_c_copies_every_selected_transcript(monkeypatch, tmp_path):
    """Ctrl+C must match "Copy selected", not yield only the current cell."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    copied: list[str] = []
    monkeypatch.setattr(clipboard_copy, "_writer", copied.append)
    dialog = _make_dialog(
        tmp_path,
        [_entry(text="one"), _entry(text="two"), _entry(text="three")],
    )
    dialog.show()
    app.processEvents()
    dialog._select_rows([0, 1, 2])
    dialog._on_selection_changed()

    dialog._table.setFocus()
    # The dialog installs a QtGui.QShortcut on the table.
    dialog._copy_shortcut.activated.emit()
    app.processEvents()

    assert copied, "Ctrl+C produced no clipboard write"
    assert copied[-1].count("one") == 1
    assert copied[-1].count("two") == 1
    assert copied[-1].count("three") == 1


def test_show_audio_file_reveals_the_recording(monkeypatch, tmp_path):
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    revealed: list[str] = []
    monkeypatch.setattr(
        history_dialog_module,
        "reveal_path_in_file_manager",
        lambda path: revealed.append(str(path)) or True,
    )
    dialog = _make_dialog(
        tmp_path,
        [_entry(source_audio_path=str(audio))],
        controller=_FakeController(AppSettings()),
    )

    dialog._show_selected_audio_file()

    assert revealed == [str(audio)]


def test_recordings_folder_button_opens_the_configured_directory(
    monkeypatch,
    tmp_path,
):
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    opened: list[str] = []
    monkeypatch.setattr(
        history_dialog_module,
        "open_directory",
        lambda path: opened.append(str(path)) or True,
    )
    dialog = _make_dialog(tmp_path, [_entry()], recordings_dir=recordings)

    dialog._open_recordings_folder()

    assert opened == [str(recordings)]


def test_recordings_folder_button_reports_a_missing_directory(
    monkeypatch,
    tmp_path,
):
    opened: list[str] = []
    monkeypatch.setattr(
        history_dialog_module,
        "open_directory",
        lambda path: opened.append(str(path)) or True,
    )
    warned: list[str] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        staticmethod(lambda *args, **kwargs: warned.append(str(args[2]))),
    )
    dialog = _make_dialog(
        tmp_path,
        [_entry()],
        recordings_dir=tmp_path / "never-created",
    )

    dialog._open_recordings_folder()

    assert opened == []
    assert warned and "never-created" in warned[0]


def test_retranscribe_dialog_uses_the_chosen_language_and_entry_model(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    entry = _entry(engine="local", model="large-v3-turbo")

    dialog = RetranscribeDialog(
        entry=entry,
        audio_path=audio,
        base_settings=AppSettings(
            engine="groq",
            model_size="large-v3",
            language_mode="de",
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    index = dialog._language_combo.findData("en")
    assert index >= 0
    dialog._language_combo.setCurrentIndex(index)

    settings = dialog.build_settings()

    # The entry's own transcriber is reused; only the language changes.
    assert settings.engine == "local"
    assert settings.model_size == "large-v3-turbo"
    assert settings.language_mode == "en"


def test_retranscribe_dialog_says_when_the_entrys_model_is_gone(tmp_path):
    """Retranscribing exists to repeat a run, so a substitution must be visible.

    Granite 4.1 Plus and NAR were removed on 2026-08-26. Their history entries
    still offer Retranscribe, and the picker silently fell back to another
    model -- producing a transcript that looks like a repeat of the entry but
    came from a different model.
    """
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    entry = _entry(engine="local", model="granite-speech-4.1-2b-nar")

    dialog = RetranscribeDialog(
        entry=entry,
        audio_path=audio,
        base_settings=AppSettings(engine="local", model_size="large-v3"),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    assert dialog._model_combo.findData("granite-speech-4.1-2b-nar") < 0
    note = dialog._language_note.text()
    # The recognisable name, not the raw settings id -- the note is prose the
    # user reads, and the id matches nothing on screen.
    assert local_model_short_label("granite-speech-4.1-2b-nar") in note
    assert "granite-speech-4.1-2b-nar" not in note
    assert "no longer offers" in note
    assert local_model_short_label(dialog.selected_model()) in note


def test_openrouter_retranscription_uses_the_retired_entry_models_successor(tmp_path):
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    old = "microsoft/mai-transcribe-2"
    new = "microsoft/mai-transcribe-2.5"
    entry = _entry(engine="openrouter", model=old)
    dialog = RetranscribeDialog(
        entry=entry,
        audio_path=audio,
        base_settings=AppSettings(engine="openrouter", has_openrouter_key=True),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    assert dialog._model_combo.findData(old) < 0
    assert dialog.build_settings().openrouter_model == new
    note = dialog._language_note.text()
    assert old in note and new in note
    assert entry.model == old


def test_retranscribe_dialog_says_nothing_when_the_entrys_model_is_available(
    tmp_path,
):
    """The other half: the note must stay empty for an ordinary repeat."""
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")

    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="large-v3-turbo"),
        audio_path=audio,
        base_settings=AppSettings(engine="local", model_size="large-v3"),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    assert dialog._model_combo.findData("large-v3-turbo") >= 0
    assert dialog._language_note.text() == ""


def test_the_retranscribe_note_says_when_a_model_does_not_offer_the_language(
    tmp_path,
):
    """Cohere never offers `auto`, so an entry re-run on it with `auto`
    configured lands on Cohere's first language. The note said so only for
    a model retired since; every other model made the substitution silently."""
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="large-v3"),
        audio_path=audio,
        base_settings=AppSettings(
            engine="local", model_size="large-v3", language_mode="auto"
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    dialog.show()
    QtWidgets.QApplication.processEvents()
    assert dialog._language_note.text() == ""
    reserved = dialog._language_note.height()

    assert dialog._select_data(dialog._model_combo, "cohere-transcribe-03-2026")
    QtWidgets.QApplication.processEvents()

    chosen = dialog.selected_language_mode()
    assert chosen != "auto"
    label = dialog._language_note
    note = label.text()
    assert "(auto) is not offered" in note, note
    assert f"so {chosen} was chosen" in note, note
    # Newly reachable text, same rules: nothing below the note moves, and
    # nothing is cut off.
    assert label.height() == reserved
    assert label.heightForWidth(label.width()) <= label.height()

    # Back on a model that offers the language picked meanwhile: nothing to say.
    assert dialog._select_data(dialog._model_combo, "large-v3")
    assert dialog.selected_language_mode() == chosen
    assert dialog._language_note.text() == ""
    dialog.close()


def test_the_retranscribe_note_never_moves_the_widgets_below_it(tmp_path):
    """The note's reserved area must cover its longest possible text.

    It can carry a retired-model substitution *and* a language substitution
    at once. Two reserved lines measured 38 px against the 45 px that
    combination needs, so changing the model moved the buttons below by 7 px.
    Layout shift is a hard defect in this project, so the reservation is
    pinned here rather than left to whatever the current wording happens to
    need.
    """
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")

    heights = {}
    for label, entry_model, current_model in (
        ("empty", "large-v3-turbo", "large-v3"),
        ("retired", "granite-speech-4.1-2b-nar", "large-v3"),
        ("cohere", "cohere-transcribe-03-2026", "cohere-transcribe-03-2026"),
        ("retired+cohere", "granite-speech-4.1-2b-nar", "cohere-transcribe-03-2026"),
    ):
        dialog = RetranscribeDialog(
            entry=_entry(engine="local", model=entry_model),
            audio_path=audio,
            base_settings=AppSettings(engine="local", model_size=current_model),
            transcribe=lambda *args, **kwargs: (True, ""),
        )
        dialog.show()
        QtWidgets.QApplication.processEvents()
        note = dialog._language_note
        heights[label] = note.height()
        # Nothing may be cut off either: a reservation that hides half the
        # warning is not better than one that moves the layout.
        if note.text():
            assert note.heightForWidth(note.width()) <= note.height(), label
        dialog.close()

    assert heights["retired+cohere"] > 0
    assert len(set(heights.values())) == 1, heights


def test_the_retranscribe_note_is_not_clipped_at_the_dialog_minimum_width():
    """The reservation is a line count; the note's real height is a wrap.

    The dialog is resizable down to `_MINIMUM_SIZE` and has a size grip, so
    the reserved three lines are only enough at the width they were measured
    at. Narrower, the worst-case note needs more, and what falls off the
    bottom is the *last* sentence -- the language substitution sentence. The note therefore
    carries `heightForWidth`, which this pins at the narrowest size the user
    can actually drag the dialog to.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="granite-speech-4.1-2b-nar"),
        audio_path=Path(__file__),
        base_settings=AppSettings(
            engine="local", model_size="cohere-transcribe-03-2026"
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    try:
        dialog.show()
        app.processEvents()
        note = dialog._language_note
        assert "is not offered" in note.text(), note.text()

        for width in (dialog.width(), 600, dialog.minimumWidth()):
            dialog.resize(width, dialog.height())
            app.processEvents()
            assert note.heightForWidth(note.width()) <= note.height(), (
                f"at dialog width {width} the note needs "
                f"{note.heightForWidth(note.width())} px but has "
                f"{note.height()}"
            )
    finally:
        dialog.close()


def test_the_retranscribe_note_does_not_move_the_layout_at_any_width():
    """Changing the model must not move anything below the note.

    A line count only covers the width it was measured at. At 560 px the
    worst-case note needs 60 px against the 54 px three lines reserve, so
    changing the model there used to move everything below it. The
    reservation is therefore re-measured from the longest note *this* dialog
    can compose, at the live width.

    Per dialog, not across dialogs: the note names the entry's own model, and
    `local_model_short_label` returns an unrecognised id verbatim, so a
    History import can make one entry's worst case legitimately taller than
    another's. What must never change is the height *within* one dialog as
    the user works the model picker.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialogs = []
    try:
        for entry_model in (
            "large-v3-turbo",
            "granite-speech-4.1-2b-nar",
            # An id no label covers, which is what a History import can carry.
            # Measured against a worst case built only from `LOCAL_MODEL_LABELS`:
            # 60 px reserved for a note that took 75 at the dialog's own
            # minimum width.
            "granite-speech-4.1-2b-plus-experimental-int8-preview-build-2026",
            # Shorter than the longest label (30 chars) but far wider drawn.
            # A character-count worst case picks the label and under-reserves
            # by ~15 px, which is the whole magnitude this test exists to
            # catch -- the length axis alone cannot see it.
            "W" * 29,
        ):
            dialog = RetranscribeDialog(
                entry=_entry(engine="local", model=entry_model),
                audio_path=Path(__file__),
                base_settings=AppSettings(
                    engine="local", model_size="cohere-transcribe-03-2026"
                ),
                transcribe=lambda *args, **kwargs: (True, ""),
            )
            dialog.show()
            app.processEvents()
            dialogs.append(dialog)

        # The last width is below each dialog's own minimum on purpose: the
        # reservation has to be right for whatever width the widget is given,
        # and only a width narrower than the one it was shown at exercises the
        # resize-time re-measurement rather than the show-time one.
        for dialog in dialogs:
            dialog.setMinimumWidth(320)
        for dialog in dialogs:
            entry_model = dialog._entry_model
            note = dialog._language_note
            for width in (dialog.width(), 600, 560, 320):
                dialog.resize(width, dialog.height())
                app.processEvents()
                heights = []
                # Every model the user can pick, which is what changes the
                # note's second name and whether it appears at all.
                for index in range(dialog._model_combo.count()):
                    dialog._model_combo.setCurrentIndex(index)
                    app.processEvents()
                    heights.append(note.height())
                    assert note.heightForWidth(note.width()) <= note.height(), (
                        f"{entry_model} at width {width}, model "
                        f"{dialog.selected_model()}: the note needs "
                        f"{note.heightForWidth(note.width())} px but has "
                        f"{note.height()}"
                    )
                assert len(set(heights)) == 1, (
                    f"{entry_model} at dialog width {width}: picking a "
                    f"different model changed the note height across "
                    f"{sorted(set(heights))}, so everything below it moved"
                )
    finally:
        for dialog in dialogs:
            dialog.close()


def test_the_reserved_note_height_covers_every_substitutable_model_name():
    """The reservation must cover the worst case, not a guess at which it is.

    Two shortcuts were tried and both under-reserved, because the quantity
    being reserved is a *wrapped* height:

    * `key=len` -- character count is not drawn width. A 29-character run of
      `W` draws wider than the 30-character longest label.
    * `key=horizontalAdvance` -- drawn width is not wrapped height, and a key
      is only sound if it orders the quantity being maximised. It does not:
      two names one pixel apart can fall on opposite sides of a line break.
      With the names shipping today no under-reservation from this key could
      be produced at any dialog width from 200 to 1100, so it is guarded
      against rather than caught in the act.

    Measuring every candidate through the polished label is the only key
    that cannot be wrong, and it is not merely insurance: the advance key
    picks a candidate up to 15 px shorter than the tallest, leaving the
    reservation 6 px short once the 54 px floor has absorbed the rest, for 8
    of the 18 entry names measured. This asserts that directly: whatever the
    dialog reserved, no candidate may exceed it.

    **The floor comes off before measuring so that this test measures the way
    production does -- not because it changes this assertion's verdict.**
    `heightForWidth(w)` returns `max(wrap(w), minimumHeight())` and `reserved`
    is that same `minimumHeight()`, so `needed <= reserved` reduces to
    `wrap <= reserved` either way, and even the number reported on failure is
    identical. An earlier version of this docstring claimed the assertion
    "holds no matter what the code does" without the clearing; that is wrong,
    and it is the clamp being idempotent against exactly this comparison.

    Where the clamp really did invalidate measurements is anything that
    compares candidates with *each other*, and the production `max()` that
    accumulates over readings: with the floor installed all 15 candidates
    report the same value at every width, which is one installed floor read
    841 times.

    The width list is a sweep, not five points: across 560 to 1400 the
    candidates disagree at only 98 to 134 widths depending on the entry, and
    no hand-picked list found the band.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="granite-speech-4.1-2b-nar"),
        audio_path=Path(__file__),
        base_settings=AppSettings(
            engine="local", model_size="cohere-transcribe-03-2026"
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    try:
        dialog.show()
        app.processEvents()
        note = dialog._language_note
        assert dialog._worst_case_notes, "no candidates were built"

        dialog.setMinimumWidth(320)
        # Each iteration resizes first, so `note.width()` is the width the
        # measurement is taken at. 399 and 320 are below the shipped
        # `_MINIMUM_SIZE`, reachable only because of the `setMinimumWidth`
        # above; they are here to widen the sweep.
        widths = [dialog.width(), 399, 320, *range(560, 1101, 7)]
        for width in widths:
            dialog.resize(width, dialog.height())
            app.processEvents()
            reserved = note.minimumHeight()
            original = note.text()
            try:
                note.setMinimumHeight(0)
                for candidate in dialog._worst_case_notes:
                    note.setText(candidate)
                    needed = note.heightForWidth(note.width())
                    assert needed <= reserved, (
                        f"at dialog width {width} the note reserves {reserved} px "
                        f"but this substitution needs {needed} px: {candidate!r}"
                    )
            finally:
                note.setText(original)
                note.setMinimumHeight(reserved)
    finally:
        dialog.close()


def test_widening_the_dialog_gives_the_reserved_note_height_back():
    """The reservation could only ever grow, so a drag narrowed it forever.

    `heightForWidth` is floored by `minimumHeight` -- measured on a bare
    label, one identical call returns 15 px at a minimum of 0 and 400 px at a
    minimum of 400 -- and the reservation *is* that minimum. Measuring through
    the label as it stood therefore read the previous reservation back, so
    `max(...)` over the readings never returned anything smaller. Narrowing
    the dialog and widening it again left the note 6 px taller for `large-v3` and
    30 px taller for a long imported id, taken off the transcript view above
    it, while `resizeEvent` documented the reservation as correct at every
    size.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    long_id = "a-locally-converted-model-nobody-else-has-ever-heard-of-v2-int8"
    for model in ("large-v3", "granite-speech-4.1-2b-nar", long_id):
        dialog = RetranscribeDialog(
            entry=_entry(engine="local", model=model),
            audio_path=Path(__file__),
            base_settings=AppSettings(
                engine="local", model_size="cohere-transcribe-03-2026"
            ),
            transcribe=lambda *args, **kwargs: (True, ""),
        )
        try:
            dialog.show()
            app.processEvents()
            note = dialog._language_note

            dialog.resize(1100, dialog.height())
            app.processEvents()
            fresh = note.minimumHeight()

            dialog.resize(560, dialog.height())
            app.processEvents()
            narrow = note.minimumHeight()

            dialog.resize(1100, dialog.height())
            app.processEvents()
            restored = note.minimumHeight()

            assert narrow >= fresh, (
                f"{model}: narrowing did not need more room ({narrow} vs "
                f"{fresh}), so this case cannot show the ratchet"
            )
            assert restored == fresh, (
                f"{model}: the note kept {restored} px after widening back, "
                f"against {fresh} px on a fresh dialog at the same width"
            )
        finally:
            dialog.close()


def test_the_note_floor_still_fits_three_lines_of_its_own_font():
    """The floor is the backstop for the notes the candidates do not model.

    `_worst_case_notes` is built from the *local* model labels, so a remote
    entry's model id is never measured -- `_reserve_note_height`'s own comment
    says so. Three label lines at the dialog's minimum width is 45 px, and the
    floor has to stay above that or an unmeasured note moves the buttons
    below it. Nothing else pins the multiplier any more: since the reservation
    is measured per width with the previous floor cleared, dropping it to two
    lines leaves every other note test green.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="assemblyai", model="assemblyai-stt-3-7"),
        audio_path=Path(__file__),
        base_settings=AppSettings(
            engine="local", model_size="cohere-transcribe-03-2026"
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    try:
        dialog.show()
        app.processEvents()
        three_lines = dialog._language_note.fontMetrics().lineSpacing() * 3
        assert dialog._minimum_note_height >= three_lines, (
            f"the floor is {dialog._minimum_note_height} px against "
            f"{three_lines} px for three lines of the note's own font"
        )
    finally:
        dialog.close()


def test_the_note_candidates_include_every_offered_model_and_the_entrys_own():
    """A name missing from the set is a name the reservation never measured."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    imported_id = "some-model-a-history-import-carried"
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model=imported_id),
        audio_path=Path(__file__),
        base_settings=AppSettings(
            engine="local", model_size="cohere-transcribe-03-2026"
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    try:
        app.processEvents()
        entry_label = local_model_short_label(imported_id)
        candidates = dialog._worst_case_notes
        joined = " ".join(candidates)

        # As the *chosen* name, not merely somewhere in the string. The entry
        # label now leads every candidate, so a substring check against the
        # joined text is satisfied by that alone -- dropping the entry model
        # from the chosen set left this test green.
        for name in LOCAL_MODEL_LABELS:
            label = local_model_short_label(name)
            assert f"so {label} was chosen instead" in joined, name
        assert f"so {entry_label} was chosen instead" in joined, (
            "the entry's own name is never offered as the chosen model, so a "
            "note substituting it is never measured"
        )

        # And the entry's name in the first position of every candidate. The
        # set used to pair one name with itself, which is a sentence
        # `_update_substitution_note` cannot produce: it takes the first name
        # from the entry and the second from the picker.
        for candidate in candidates:
            assert f"recorded with '{entry_label}'" in candidate, candidate
    finally:
        dialog.close()


def test_the_reservation_fits_the_note_the_dialog_actually_builds():
    """The other coverage test is self-referential; this one is not.

    `test_the_reserved_note_height_covers_every_substitutable_model_name`
    measures the dialog's own `_worst_case_notes` against the reservation
    computed from those same candidates, so it cannot see a candidate set
    that models the wrong string -- and it did: each candidate used one name
    twice, while `_update_substitution_note` uses the entry's model for the
    first name and the *selected* model for the second, so no candidate was a
    sentence the dialog could display.

    This walks the model picker instead and measures whatever the real note
    builder produces.

    What it catches, mutation-checked: a reservation that measures only some
    candidates, and one that stops re-measuring when the width changes.
    Narrowing the set to a single *tall* name still leaves it green -- that is
    what its sibling's floor-cleared sweep is for -- but the three widths
    added at the end (678, 684, 690) are the band where the candidates
    actually diverge for this entry model, which no hand-picked list had
    reached.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="granite-speech-4.1-2b-nar"),
        audio_path=Path(__file__),
        base_settings=AppSettings(
            engine="local", model_size="cohere-transcribe-03-2026"
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    try:
        dialog.show()
        app.processEvents()
        note = dialog._language_note
        combo = dialog._model_combo
        assert combo.count() > 1, "no models offered, so nothing is measured"

        dialog.setMinimumWidth(320)
        for width in (dialog.width(), 640, 560, 399, 320, 678, 684, 690):
            dialog.resize(width, dialog.height())
            app.processEvents()
            reserved = note.minimumHeight()
            for index in range(combo.count()):
                combo.setCurrentIndex(index)
                dialog._update_substitution_note("auto")
                app.processEvents()
                needed = note.heightForWidth(note.width())
                assert needed <= reserved, (
                    f"at dialog width {width}, selecting "
                    f"{combo.itemText(index)!r} builds a note needing "
                    f"{needed} px against {reserved} px reserved: "
                    f"{note.text()!r}"
                )
    finally:
        dialog.close()


def test_retranscribe_dialog_reports_a_deleted_audio_file(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(),
        audio_path=tmp_path / "gone.wav",
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (True, "unreachable"),
    )

    dialog._start_run()

    assert "no longer available" in dialog._status_label.text()
    assert not dialog._run_button.isEnabled()


def test_retranscribe_dialog_empty_result_is_not_saved_to_history(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(),
        audio_path=tmp_path / "clip.wav",
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    dialog._on_finished(True, "")

    assert "Failed" in dialog._status_label.text()
    assert not dialog._copy_button.isEnabled()


def test_retranscribe_dialog_shows_the_result_and_enables_copy(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(),
        audio_path=tmp_path / "gone.wav",
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (True, "new text"),
    )

    dialog._on_finished(True, "new text")

    assert dialog._result_text.toPlainText() == "new text"
    assert dialog._copy_button.isEnabled()


def test_retranscribe_dialog_never_resizes_around_its_content(tmp_path):
    """Progress, a long error, and a long result must not move the dialog."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(),
        audio_path=tmp_path / "recording.wav",
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    dialog.show()
    app.processEvents()
    baseline = dialog.size()

    dialog._set_status("Transcribing... (137s)")
    app.processEvents()
    assert dialog.size() == baseline

    dialog._on_finished(False, "Failed: " + "a long provider error " * 8)
    app.processEvents()
    assert dialog.size() == baseline

    dialog._on_finished(True, "ein neues transkript " * 40)
    app.processEvents()
    assert dialog.size() == baseline


def _status_row_dialog(tmp_path, point_size: float):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    font = app.font()
    font.setPointSizeF(point_size)
    app.setFont(font)
    dialog = RetranscribeDialog(
        entry=_entry(),
        audio_path=tmp_path / "recording.wav",
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    dialog.show()
    app.processEvents()
    return app, dialog


def _button_row_rects(dialog):
    return {
        name: button.geometry()
        for name, button in (
            ("copy", dialog._copy_button),
            ("run", dialog._run_button),
            ("close", dialog._close_button),
        )
    }


@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_retranscribe_status_line_costs_no_height_and_moves_no_button(
    tmp_path, point_size
):
    """The status line shares the button row; no empty band sits above it.

    It used to be a reserved, fixed-height line of its own: a blank strip
    (24 px with the layout spacing at 9 pt) above the buttons on every open.
    In the row it takes the room the stretch left over, so the transcript
    panes end one layout spacing above the buttons whatever it says, and no
    button moves when the text changes.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original = app.font()
    try:
        app, dialog = _status_row_dialog(tmp_path, point_size)
        splitter = dialog.findChild(QtWidgets.QSplitter)
        button_top = min(r.top() for r in _button_row_rects(dialog).values())
        spacing = dialog.layout().spacing()
        assert button_top - splitter.geometry().bottom() - 1 == spacing

        # The label sits inside the buttons' vertical extent: no row of its own.
        label = dialog._status_label.geometry()
        run = dialog._run_button.geometry()
        assert run.top() <= label.top() and label.bottom() <= run.bottom()

        before = _button_row_rects(dialog)
        for message, kwargs in (
            ("Transcribing... (137s)", {}),
            ("Failed: " + "a long provider error " * 12, {"error": True}),
            ("Done. Saved to history as a new entry.", {"success": True}),
            ("", {}),
        ):
            dialog._set_status(message, **kwargs)
            app.processEvents()
            assert _button_row_rects(dialog) == before, message
            assert dialog._status_label.geometry().height() <= run.height()
        dialog.close()
    finally:
        app.setFont(original)


@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_retranscribe_status_line_never_cuts_a_message_unreadably(
    tmp_path, point_size
):
    """A message too long for the row is shortened with an ellipsis, and its
    whole text stays readable (tooltip, `text()`, Copy); the dialog's own
    messages fit the row at the default size at every font size."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original = app.font()
    try:
        app, dialog = _status_row_dialog(tmp_path, point_size)
        label = dialog._status_label
        for message in (
            "Transcribing... (137s)",
            "Done. Saved to history as a new entry.",
            "The audio file is no longer available.",
        ):
            dialog._set_status(message)
            app.processEvents()
            assert QtWidgets.QLabel.text(label) == message, (point_size, message)

        width = dialog.width()
        long_message = "Failed: " + "a long provider error " * 12
        dialog._set_status(long_message, error=True)
        app.processEvents()
        assert QtWidgets.QLabel.text(label).endswith("…")
        assert label.text() == long_message
        assert label.toolTip() == long_message
        assert dialog.width() == width
        dialog.close()
    finally:
        app.setFont(original)


@pytest.mark.parametrize(
    "message",
    [
        "Failed: <h1>502 Bad Gateway</h1><p>nginx",
        "Failed: <br><br><br>x",
    ],
)
def test_a_provider_error_with_markup_is_shown_as_text_and_moves_nothing(
    tmp_path, message
):
    """A gateway's HTML error page reached the status line and was rendered as
    rich text: the label grew to 64-126 px and the buttons moved. The label is
    plain text, so the tags are the text."""
    app, dialog = _status_row_dialog(
        tmp_path, QtWidgets.QApplication.font().pointSizeF()
    )
    before = _button_row_rects(dialog)
    height = dialog._status_label.height()

    dialog._set_status(message, error=True)
    app.processEvents()

    assert _button_row_rects(dialog) == before
    assert dialog._status_label.height() == height
    assert dialog._status_label.textFormat() == QtCore.Qt.PlainText
    assert "<" in QtWidgets.QLabel.text(dialog._status_label)
    assert dialog._status_label.text() == message
    dialog.close()


def test_retranscribe_dialog_is_resizable(tmp_path):
    """A long transcript needs a bigger window, so nothing may fix the size."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(),
        audio_path=tmp_path / "recording.wav",
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    dialog.show()
    app.processEvents()

    assert dialog.minimumSize() != dialog.maximumSize()
    # A size the screen can grant: the window manager clamps a top-level
    # window to the available area, and a fixed 900x800 came back as 900x749
    # on the 1024x768 CI runner although the dialog was resizable.
    available = dialog.screen().availableGeometry()
    target = QtCore.QSize(
        min(900, available.width() - 80), min(800, available.height() - 80)
    )
    assert target != dialog.size()
    dialog.resize(target)
    app.processEvents()

    assert dialog.size() == target


def test_retranscribe_dialog_preselects_the_entry_engine_and_model(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="cohere-transcribe-03-2026"),
        audio_path=tmp_path / "recording.wav",
        # Deliberately different from the entry: the entry wins.
        base_settings=AppSettings(engine="groq", model_size="large-v3"),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    assert dialog.selected_engine() == "local"
    assert dialog.selected_model() == "cohere-transcribe-03-2026"


def test_retranscribe_dialog_switches_model_with_the_engine(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="cohere-transcribe-03-2026"),
        audio_path=tmp_path / "recording.wav",
        base_settings=AppSettings(engine="local", language_mode="de"),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    dialog._engine_combo.setCurrentIndex(dialog._engine_combo.findData("groq"))

    # The model list follows the engine, and the built settings write the
    # value into that engine's own field.
    assert dialog.selected_model() in {value for value, _ in _GROQ_CHOICES}
    settings = dialog.build_settings()
    assert settings.engine == "groq"
    assert settings.groq_model == dialog.selected_model()

    # Returning to the entry's engine restores the entry's own model.
    dialog._engine_combo.setCurrentIndex(dialog._engine_combo.findData("local"))
    assert dialog.selected_model() == "cohere-transcribe-03-2026"


def test_retranscribe_dialog_offers_only_languages_the_model_supports(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="granite-5.0-470m-turboctc-multi"),
        audio_path=tmp_path / "recording.wav",
        base_settings=AppSettings(engine="local", language_mode="de"),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    offered = {
        dialog._language_combo.itemData(index)
        for index in range(dialog._language_combo.count())
    }

    # The TurboCTC graph detects the language itself; German is not a choice.
    assert offered == {"auto"}
    assert dialog.selected_language_mode() in offered


def test_retranscribe_dialog_offers_auto_and_explicit_languages_for_cohere_v2(tmp_path):
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model="cohere-transcribe-2.0-nano"),
        audio_path=tmp_path / "recording.wav",
        base_settings=AppSettings(engine="local", language_mode="de"),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    try:
        assert dialog.selected_model() == "cohere-transcribe-2.0-nano"
        offered = {
            dialog._language_combo.itemData(index)
            for index in range(dialog._language_combo.count())
        }
        assert offered == {
            "auto",
            "ar",
            "de",
            "el",
            "en",
            "es",
            "fr",
            "it",
            "ja",
            "ko",
            "nl",
            "pl",
            "pt",
            "vi",
            "zh",
        }
    finally:
        dialog.close()
        dialog.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def test_retranscribe_dialog_keeps_a_failure_visible(tmp_path):
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(),
        audio_path=tmp_path / "gone.wav",
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (False, "boom"),
    )

    dialog._on_finished(False, "boom")

    assert "boom" in dialog._status_label.text()
    assert not dialog._copy_button.isEnabled()


def _reserving_dialog(entry_model="granite-speech-4.1-2b-nar"):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dialog = RetranscribeDialog(
        entry=_entry(engine="local", model=entry_model),
        audio_path=Path(__file__),
        base_settings=AppSettings(
            engine="local", model_size="cohere-transcribe-03-2026"
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )
    dialog.show()
    app.processEvents()
    return dialog, app


def test_a_measurement_puts_the_notes_real_text_back():
    """The measurement types 15 candidate strings into the live label.

    Without the restore the note keeps whichever candidate was measured last
    -- which is the one pairing the retired model with *itself*, so the dialog
    said "'IBM Granite Speech 4.1 2B NAR' ... so IBM Granite Speech 4.1 2B NAR
    was chosen instead" instead of naming the model that will actually run. A
    false statement about the run, produced by resizing the window.
    """
    dialog, app = _reserving_dialog()
    try:
        # Recomputed rather than read: showing the dialog already ran one
        # measurement, so reading the label first would compare the corrupted
        # text against itself and pass under the very mutation this pins.
        dialog._update_substitution_note()
        expected = dialog._language_note.text()
        assert expected, "the entry produces no substitution note to check"

        dialog.resize(dialog.width() + 37, dialog.height())
        app.processEvents()

        assert dialog._language_note.text() == expected, (
            "the note kept a measurement candidate instead of its own text: "
            f"{dialog._language_note.text()!r}"
        )
    finally:
        dialog.deleteLater()


@pytest.mark.parametrize(
    ("label", "raise_after_candidates", "cache_may_advance"),
    [
        ("during the candidate loop", False, False),
        ("in the restore that follows it", True, True),
    ],
)
def test_a_measurement_that_dies_leaves_a_reservation_installed(
    monkeypatch, label, raise_after_candidates, cache_may_advance
):
    """A raise must never leave the note with no reservation at all.

    The two raise points used to be handled by two different constructs, and
    only the first worked: an `except` arm reinstalled the previous floor, but
    it does not cover the `finally` below it, so a raise from the text restore
    skipped both statements that install a floor and left it at 0. Changing
    the model then moved everything under the note -- 54 to 15 to 30 px of
    note height -- until some later resize happened to re-measure.

    The width cache is the other half. It may only advance for a measurement
    that actually completed: recorded while the floor is still 0, the next
    call at the same width short-circuits and keeps the 0.
    """
    dialog, app = _reserving_dialog()
    try:
        dialog.resize(900, dialog.height())
        app.processEvents()
        note = dialog._language_note
        floor_before = note.minimumHeight()
        assert floor_before > 0, "nothing was reserved to begin with"

        original_set_text = note.setText
        calls: list[str] = []
        limit = len(dialog._worst_case_notes) if raise_after_candidates else 3

        def _explode(value):
            calls.append(value)
            original_set_text(value)
            if len(calls) > limit:
                raise RuntimeError(f"the measurement died {label}")

        monkeypatch.setattr(note, "setText", _explode)
        # Cleared rather than resized: a resize runs the measurement from
        # inside `resizeEvent`, where the raise never reaches this frame.
        dialog._reserved_note_width = -1

        with pytest.raises(RuntimeError):
            dialog._reserve_note_height()

        assert note.minimumHeight() == floor_before, (
            f"{label}: the note was left with no reservation at all"
        )
        advanced = dialog._reserved_note_width != -1
        assert advanced is cache_may_advance, (
            f"{label}: the width cache is {dialog._reserved_note_width} for a "
            f"measurement that {'completed' if cache_may_advance else 'did not'}"
        )
    finally:
        dialog.deleteLater()


def test_the_reservation_never_drops_below_the_three_line_floor():
    """The floor is the backstop for the notes that are never measured.

    A remote entry's model id is not among the candidates, so at a width where
    every measured candidate fits in one line the reservation must still be
    the three-line minimum rather than that one line.
    """
    dialog, app = _reserving_dialog("large-v3")
    try:
        dialog.resize(1400, dialog.height())
        app.processEvents()

        assert dialog._language_note.minimumHeight() == dialog._minimum_note_height, (
            "a wide dialog reserved less than the constant floor"
        )
    finally:
        dialog.deleteLater()


def test_retranscribe_offers_the_custom_endpoints_saved_model_list(tmp_path):
    """Settings offers the list from the last Refresh; retranscription with
    the custom endpoint offered only the entry's and the configured model."""
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")

    dialog = RetranscribeDialog(
        entry=_entry(engine="custom", model="whisper-1"),
        audio_path=audio,
        base_settings=AppSettings(
            engine="custom",
            custom_endpoint="http://gateway.example/v1",
            custom_model="whisper-1",
            custom_models=("whisper-1", "gemini-2.5-flash"),
            custom_models_endpoint="http://gateway.example/v1",
        ),
        transcribe=lambda *args, **kwargs: (True, ""),
    )

    assert dialog._model_combo.findData("gemini-2.5-flash") >= 0
    assert dialog._model_combo.findData("whisper-1") >= 0


_RETRANSCRIPTION_THREAD = "stt_app_history_retranscription"


def _join_retranscription_threads(timeout: float = 5.0) -> None:
    for thread in threading.enumerate():
        if thread.name == _RETRANSCRIPTION_THREAD:
            thread.join(timeout)
            assert not thread.is_alive(), "the retranscription worker never ended"


def _process_events_until(condition, timeout: float = 5.0) -> bool:
    app = QtWidgets.QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_a_closed_retranscribe_dialog_is_not_kept_alive_by_its_run(tmp_path):
    """The owner's crash (2026-10-23): closing Retranscribe mid-run.

    `QDialog.exec()` hands the dialog to Python ownership, so it dies with its
    last Python reference. The worker used to capture the dialog, held that
    last reference once the dialog was closed, and released it at the end of
    the run -- destroying a QWidget on the worker thread ("Timers cannot be
    stopped from another thread", then an abort or access violation). A dialog
    without a parent has the same ownership, without needing `exec()` here.
    """
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    started = threading.Event()
    release = threading.Event()

    def _blocking_transcribe(path, settings, progress_callback):
        started.set()
        release.wait(10)
        progress_callback("Transcribing with a model")
        return True, "retranscribed text"

    dialog = RetranscribeDialog(
        entry=_entry(source_audio_path=str(audio)),
        audio_path=audio,
        base_settings=AppSettings(),
        transcribe=_blocking_transcribe,
    )
    dialog._start_run()
    assert started.wait(5)
    alive = weakref.ref(dialog)
    dialog.close()
    del dialog
    keep = None
    try:
        gc.collect()
        QtWidgets.QApplication.instance().processEvents()
        assert alive() is None, (
            "the running retranscription keeps the closed dialog alive, so "
            "its end destroys the dialog on the worker thread"
        )
    finally:
        # Without the fix, the last reference must still drop here, on the
        # GUI thread, or this test itself would crash the run.
        keep = alive()
        release.set()
        _join_retranscription_threads()
        QtWidgets.QApplication.instance().processEvents()
        del keep


class _Signal:
    """Records what is emitted, like the controller's Qt signal."""

    def __init__(self):
        self.emitted: list[str] = []

    def emit(self, message):
        self.emitted.append(message)


class _BlockingController:
    """Saves the transcript to history the way the controller does, on the
    calling (worker) thread, once the test releases it -- or fails with
    ``failure`` without saving."""

    def __init__(self, settings, history_store, failure=None):
        self.settings = settings
        self._history_store = history_store
        self._failure = failure
        self.started = threading.Event()
        self.release = threading.Event()
        self.background_transcription_failed = _Signal()

    def transcribe_audio_file(
        self, path, settings_override=None, progress_callback=None
    ):
        self.started.set()
        self.release.wait(10)
        if progress_callback is not None:
            progress_callback("Transcribing with a model")
        if self._failure is not None:
            return False, self._failure
        self._history_store.add_entry(
            _entry(text="the right language", mode="import", source_audio_path=path),
            20,
        )
        return True, "the right language"


def _start_and_close_the_retranscribe_dialog(controller, closed):
    """Runs inside History's `exec()` of the Retranscribe dialog: starts the
    run, then closes the dialog while the run waits for `controller.release`."""
    # Not `findChild`: a child returned through it is handed to its parent's
    # ownership, which would keep it alive here regardless.
    (retranscribe,) = [
        widget
        for widget in QtWidgets.QApplication.topLevelWidgets()
        if isinstance(widget, RetranscribeDialog) and widget.isVisible()
    ]
    retranscribe._start_run()
    assert controller.started.wait(5)
    closed.append(weakref.ref(retranscribe))
    retranscribe.close()


def test_a_retranscription_closed_mid_run_reaches_history_and_its_list(
    monkeypatch, tmp_path
):
    """The owner's sequence: retranscribe, close the dialog during the run,
    delete the other entry of the same recording, let the run finish.

    The transcript must land in history and show in the open History list,
    the deleted entry must not take the shared audio file with it, and the
    closed dialog must be gone before the run ends (destroyed on the GUI
    thread, not by the worker).
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording_20261018_230000_000000.wav"
    audio.write_bytes(b"RIFF")
    wrong_language = _entry(text="wrong language", source_audio_path=str(audio))
    earlier_retry = _entry(
        text="earlier retry", mode="import", source_audio_path=str(audio)
    )
    dialog = _make_dialog(tmp_path, [wrong_language, earlier_retry])
    controller = _BlockingController(
        AppSettings(history_max_items=20), dialog._history_store
    )
    dialog._controller = controller
    dialog.show()
    app.processEvents()
    dialog._select_rows([dialog._entries.index(wrong_language)])
    retranscribe_dialogs = []
    QtCore.QTimer.singleShot(
        0,
        lambda: _start_and_close_the_retranscribe_dialog(
            controller, retranscribe_dialogs
        ),
    )
    dialog._retranscribe_selected()
    try:
        gc.collect()
        app.processEvents()
        assert retranscribe_dialogs and retranscribe_dialogs[0]() is None, (
            "the closed Retranscribe dialog outlives its call; the run would "
            "release it on the worker thread"
        )

        dialog._select_rows([dialog._entries.index(earlier_retry)])
        monkeypatch.setattr(
            QtWidgets.QMessageBox,
            "question",
            staticmethod(lambda *args, **kwargs: QtWidgets.QMessageBox.Yes),
        )
        dialog._delete_selected()
    finally:
        # As in the test above: a dialog the worker still holds must lose its
        # last reference here, on the GUI thread.
        keep = retranscribe_dialogs[0]() if retranscribe_dialogs else None
        controller.release.set()
        _join_retranscription_threads()
        app.processEvents()
        del keep

    assert _process_events_until(
        lambda: any(entry.text == "the right language" for entry in dialog._entries)
    ), "History did not show the transcript of a run whose dialog was closed"
    assert [entry.text for entry in dialog._history_store.load()] == [
        "wrong language",
        "the right language",
    ]
    assert audio.is_file(), "deleting an entry removed the audio another one uses"


def test_a_history_reopened_during_a_run_shows_its_entry_when_the_run_ends(
    tmp_path,
):
    """Retranscribe, close it, close History, reopen History before the run
    ends: the new History loaded its list before the save, and the run's
    refresh went to the closed one. Whichever History is open now reloads."""
    from stt_app import main as main_module

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording_20261023_100000_000000.wav"
    audio.write_bytes(b"RIFF")
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry(text="wrong language", source_audio_path=str(audio))])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    controller = _BlockingController(AppSettings(history_max_items=20), history_store)
    presenter = main_module._HistoryDialogPresenter(
        history_store=history_store,
        settings_store=settings_store,
        on_history_limit_changed=lambda _limit: None,
        controller=controller,
    )
    first = presenter.open()
    assert _process_events_until(lambda: len(first._entries) == 1)
    first._select_rows([0])
    closed = []
    QtCore.QTimer.singleShot(
        0, lambda: _start_and_close_the_retranscribe_dialog(controller, closed)
    )
    first._retranscribe_selected()
    try:
        first.close()
        app.processEvents()
        second = presenter.open()
        assert second is not first
        assert _process_events_until(lambda: len(second._entries) == 1)
    finally:
        keep = closed[0]() if closed else None
        controller.release.set()
        _join_retranscription_threads()
        app.processEvents()
        del keep

    assert _process_events_until(
        lambda: any(entry.text == "the right language" for entry in second._entries)
    ), "the History open when the run ended did not show its transcript"


def test_a_failure_whose_dialog_was_closed_reaches_the_tray_and_the_log(
    caplog, tmp_path
):
    """Closed mid-run, the dialog was gone when the run failed, and the log
    said only "ok=False chars=0": a failure nobody saw. It now goes to the
    tray and the log, neither of which gets the transcript it carries."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording_20261023_100000_000000.wav"
    audio.write_bytes(b"RIFF")
    dialog = _make_dialog(tmp_path, [_entry(source_audio_path=str(audio))])
    failure = unsaved_transcript_failure(
        "The transcript could not be saved to history (see the log).",
        "words nobody else should read",
    )
    controller = _BlockingController(
        AppSettings(history_max_items=20), dialog._history_store, failure=failure
    )
    dialog._controller = controller
    dialog.show()
    app.processEvents()
    dialog._select_rows([0])
    closed = []
    QtCore.QTimer.singleShot(
        0, lambda: _start_and_close_the_retranscribe_dialog(controller, closed)
    )
    with caplog.at_level("INFO", logger="stt_app.history_dialog"):
        dialog._retranscribe_selected()
        try:
            gc.collect()
            app.processEvents()
        finally:
            keep = closed[0]() if closed else None
            controller.release.set()
            _join_retranscription_threads()
            app.processEvents()
            del keep
        assert _process_events_until(
            lambda: controller.background_transcription_failed.emitted
        ), "the failure of a closed dialog's run reached no one"

    reason = "The transcript could not be saved to history (see the log)."
    assert controller.background_transcription_failed.emitted == [
        f"Retranscription from History failed: {reason}"
    ]
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "stt_app.history_dialog" and record.levelname == "WARNING"
    ]
    assert warnings == [f"history_retranscription_failed reason={reason}"]
    assert "words nobody else should read" not in caplog.text


def test_a_failure_arriving_while_the_dialog_closes_still_reaches_someone(tmp_path):
    """`done()` hides the dialog before its last reference goes. A failure
    delivered in between found the dialog alive, so `if_gone` did not run,
    and the hidden dialog showed it to no one (review: 26-64 of 300 runs)."""
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    unseen = []
    release = threading.Event()

    def _failing_transcribe(path, settings, progress_callback):
        release.wait(10)
        return False, "the provider refused"

    dialog = RetranscribeDialog(
        entry=_entry(source_audio_path=str(audio)),
        audio_path=audio,
        base_settings=AppSettings(),
        transcribe=_failing_transcribe,
        on_unseen_failure=unseen.append,
    )
    dialog.show()
    dialog._start_run()
    release.set()
    _join_retranscription_threads()  # the failure is posted, not yet delivered
    dialog.close()  # hidden, but alive when the failure arrives

    assert _process_events_until(lambda: not dialog._running)
    assert unseen == ["the provider refused"]


def test_a_transcript_history_refused_is_shown_where_it_can_be_copied(tmp_path):
    """The carried transcript sat in the one-line status (about 600 px wide),
    with the result area empty and Copy disabled."""
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    dialog = RetranscribeDialog(
        entry=_entry(source_audio_path=str(audio)),
        audio_path=audio,
        base_settings=AppSettings(),
        transcribe=lambda *args, **kwargs: (False, ""),
    )
    dialog.show()
    reason = "The transcript could not be saved to history (see the log)."
    transcript = "a long transcript " * 300

    dialog._on_finished(False, unsaved_transcript_failure(reason, transcript))

    assert dialog._status_label.text() == f"Failed: {reason}"
    assert dialog._result_text.toPlainText() == transcript
    assert dialog._copy_button.isEnabled()


def test_a_failure_the_open_dialog_shows_is_not_reported_again(tmp_path):
    """The tray report is for a failure no dialog shows, not a second copy."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"RIFF")
    unseen = []
    release = threading.Event()

    def _failing_transcribe(path, settings, progress_callback):
        release.wait(10)
        return False, "the provider refused"

    dialog = RetranscribeDialog(
        entry=_entry(source_audio_path=str(audio)),
        audio_path=audio,
        base_settings=AppSettings(),
        transcribe=_failing_transcribe,
        on_unseen_failure=unseen.append,
    )
    dialog.show()
    dialog._start_run()
    release.set()
    _join_retranscription_threads()

    assert _process_events_until(lambda: not dialog._running)
    app.processEvents()
    assert dialog._status_label.text() == "Failed: the provider refused"
    assert unseen == []
