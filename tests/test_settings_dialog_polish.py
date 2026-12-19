"""Labels, hints and enabled states of the Settings dialog (round 41).

Each test pins one decision of `docs/agents/settings-dialog.md`, "Round 41:
wording and enabled states": which control is greyed out and why the reason
is on screen, which value is the default, and which name a setting has.
"""

from __future__ import annotations

import pytest
from PySide6 import QtWidgets

from stt_app import config
from stt_app.overlay_ui import PIN_BUTTON_FLOATING_TEXT, PIN_BUTTON_PINNED_TEXT
from stt_app.personal_corrections_dialog import PersonalCorrectionsDialog
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_dialog_helpers import local_model_short_label
from stt_app.settings_store import AppSettings


class _Store:
    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings

    def load(self) -> AppSettings:
        return self._settings

    def save(self, settings: AppSettings) -> None:
        self._settings = settings


class _Secrets:
    def get_api_key(self, _provider: str) -> None:
        return None

    def get_api_key_source(self, _provider: str) -> str:
        return ""


class _Logger:
    def diagnostics_text(self) -> str:
        return ""


@pytest.fixture
def make_dialog(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(
        "stt_app.settings_dialog._scan_cached_models", lambda _model_dir: []
    )
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    made: list[SettingsDialog] = []

    def build(settings: AppSettings | None = None) -> SettingsDialog:
        dialog = SettingsDialog(
            settings_store=_Store(settings or AppSettings()),
            secret_store=_Secrets(),
            app_logger=_Logger(),
        )
        made.append(dialog)
        return dialog

    yield build
    for dialog in made:
        dialog.close()
    app.processEvents()


def _select_engine(dialog: SettingsDialog, engine: str, model: str = "") -> None:
    dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData(engine))
    if model:
        index = dialog.model_combo.findData(model)
        assert index >= 0, model
        dialog.model_combo.setCurrentIndex(index)


def _webgpu_models_phrase() -> str:
    return " and ".join(
        local_model_short_label(model) for model in config.LOCAL_WEBGPU_MODEL_SIZES
    )


# --- 3. "Keep ONNX model loaded" is never greyed out -------------------------
#
# Greying it for the selected model was tried and rejected: the Import Audio
# tab and a History retranscription pick their own engine and model and read
# the checkbox through `_build_current_settings`, so a Cohere import would run
# with a value the user could not change while another model was selected.


@pytest.mark.parametrize(
    ("engine", "model"),
    [
        ("local", "cohere-transcribe-03-2026"),
        ("local", "granite-speech-5.0-2b"),
        ("local", config.DEFAULT_MODEL_SIZE),
        ("local", "nemotron-3.5-asr-streaming-0.6b-int4"),
        ("local", "large-v3"),
        ("openai", ""),
    ],
)
def test_keep_onnx_loaded_stays_enabled_whatever_is_selected(
    make_dialog, engine: str, model: str
) -> None:
    dialog = make_dialog()
    _select_engine(dialog, engine, model)
    assert dialog.keep_onnx_model_loaded_checkbox.isEnabled()


def test_keep_onnx_loaded_says_which_models_and_which_uses(make_dialog) -> None:
    dialog = make_dialog()
    note = dialog.keep_onnx_model_loaded_note.text()
    assert _webgpu_models_phrase() in note
    for use in ("dictation", "import", "retranscription"):
        assert use in note.lower()
    # One static sentence: nothing about the current selection.
    _select_engine(dialog, "groq")
    assert dialog.keep_onnx_model_loaded_note.text() == note
    _select_engine(dialog, "local", "large-v3")
    assert dialog.keep_onnx_model_loaded_note.text() == note


def test_an_import_build_reads_the_keep_loaded_checkbox_as_it_is(
    make_dialog,
) -> None:
    """The reader that made greying wrong: another engine and model for an
    import, the checkbox's value as the user set it."""
    dialog = make_dialog()
    _select_engine(dialog, "groq")
    dialog.keep_onnx_model_loaded_checkbox.setChecked(False)
    built = dialog._build_current_settings(
        engine_override="local", model_override="cohere-transcribe-03-2026"
    )
    assert built.keep_onnx_model_loaded is False
    dialog.keep_onnx_model_loaded_checkbox.setChecked(True)
    built = dialog._build_current_settings(
        engine_override="local", model_override="cohere-transcribe-03-2026"
    )
    assert built.keep_onnx_model_loaded is True


# --- 5. Personal corrections: the count and where they apply ----------------


def test_the_corrections_button_shows_how_many_rules_there_are(
    make_dialog, monkeypatch
) -> None:
    dialog = make_dialog(
        AppSettings(personal_corrections="Splonk => Splunk\n\nAcme => ACME\n")
    )
    button = dialog.personal_corrections_button
    assert button.text() == "Edit rules (2)…"

    def delete_last(editor):
        editor.rows[-1].delete.click()
        editor.accept()
        return editor.result()

    monkeypatch.setattr(PersonalCorrectionsDialog, "exec", delete_last)
    button.click()
    assert button.text() == "Edit rules (1)…"
    button.click()
    assert button.text() == "Edit rules (0)…"


@pytest.mark.parametrize(
    "rules",
    ["not a rule\nSplonk => Splunk", "a => b\na => c", "Splonk =>"],
)
def test_the_corrections_count_is_what_the_app_would_apply(
    make_dialog, rules: str
) -> None:
    """A settings file edited outside the app can hold lines the parser
    rejects; `apply_personal_corrections` then applies none, so the button must
    not claim one per nonblank line."""
    from stt_app.personal_corrections import apply_personal_corrections

    assert apply_personal_corrections("Splonk", rules) == "Splonk"
    dialog = make_dialog(AppSettings(personal_corrections=rules))
    assert dialog.personal_corrections_button.text() == "Edit rules (0)…"


def test_the_corrections_editor_says_the_same_scope_as_the_hint(
    make_dialog, monkeypatch
) -> None:
    dialog = make_dialog()
    shown: list[str] = []

    def fake(editor):
        shown.append(editor.instructions.text())
        return QtWidgets.QDialog.Rejected

    monkeypatch.setattr(PersonalCorrectionsDialog, "exec", fake)
    dialog.personal_corrections_button.click()
    assert len(shown) == 1
    assert dialog.personal_corrections_hint_label.text() in shown[0]


def test_a_cancelled_corrections_edit_keeps_the_count(make_dialog, monkeypatch) -> None:
    dialog = make_dialog(AppSettings(personal_corrections="a => b"))

    def cancel(editor):
        editor.fillers.click()
        editor.rows[0].delete.click()
        editor.reject()
        return editor.result()

    monkeypatch.setattr(PersonalCorrectionsDialog, "exec", cancel)
    dialog.personal_corrections_button.click()
    assert dialog.personal_corrections_button.text() == "Edit rules (1)…"


def test_the_corrections_hint_says_where_they_are_applied(make_dialog) -> None:
    hint = make_dialog().personal_corrections_hint_label.text().lower()
    assert "batch" in hint
    assert "import" in hint
    assert "streaming" in hint


# --- 7. "Keep Recordings" is read only while archiving ----------------------


def test_the_recordings_limit_is_greyed_out_while_nothing_is_archived(
    make_dialog,
) -> None:
    dialog = make_dialog()
    spin = dialog.recordings_max_spin
    hint = dialog.recordings_max_hint_label
    assert not dialog.save_all_recordings_checkbox.isChecked()
    assert not spin.isEnabled()
    assert dialog.save_all_recordings_checkbox.text() in hint.text()
    # Files archived earlier are still on disk: the hint must not claim
    # there is nothing to count, it says nothing is pruned.
    assert "no recordings to count" not in hint.text()
    assert "nothing is deleted" in hint.text()
    assert "earlier" in hint.text()

    dialog.save_all_recordings_checkbox.setChecked(True)
    assert spin.isEnabled()
    assert dialog.save_all_recordings_checkbox.text() not in hint.text()
    assert "Oldest archived recordings go first" in hint.text()

    dialog.save_all_recordings_checkbox.setChecked(False)
    assert not spin.isEnabled()


def test_the_recordings_limit_keeps_its_value_while_greyed_out(make_dialog) -> None:
    dialog = make_dialog(
        AppSettings(recordings_max_count=25, save_all_recordings=False)
    )
    assert not dialog.recordings_max_spin.isEnabled()
    assert dialog.recordings_max_spin.value() == 25
    dialog._save_button.click()
    assert dialog._settings_store.load().recordings_max_count == 25


# --- 13. The silence threshold has readers beyond the gate ------------------


def test_the_silence_threshold_stays_editable_with_the_gate_off(make_dialog) -> None:
    """A cloud engine that splits a long recording reads it with the gate off,
    and Import and Retranscribe pick their own engine, so some reader is always
    one click away."""
    dialog = make_dialog(AppSettings(silence_gate_enabled=False))
    assert not dialog.silence_gate_checkbox.isChecked()
    assert dialog.silence_gate_threshold_spin.isEnabled()
    note = dialog.silence_threshold_hint_label.text().lower()
    assert "gate" in note
    assert "cloud" in note
    assert "part" in note


def test_the_silence_hints_say_what_is_dropped_and_for_which_mode(
    make_dialog,
) -> None:
    dialog = make_dialog()
    gate = dialog.silence_gate_hint_label.text()
    assert "batch" in gate.lower()
    assert "speech check" in gate
    # A recording with no signal at all is not kept
    # (`controller._silence_gate_blocks`, below AUDIO_NO_SIGNAL_LEVEL).
    assert "no signal" in gate
    assert "recording_peak_level" not in gate
    threshold = dialog.silence_threshold_hint_label.text()
    assert "RMS" not in threshold
    assert "recording_peak_level" not in threshold


# --- 1. Auto-stop and skipping silence have their own hints -----------------


def test_audio_hints_explain_each_speech_detection_option(
    make_dialog,
) -> None:
    dialog = make_dialog(AppSettings(model_speech_detection_enabled=True))
    assert not dialog.vad_checkbox.isChecked()
    auto_stop_hint = dialog.vad_hint_label.text()
    assert "recording stops automatically" in auto_stop_hint
    assert "Whisper" not in auto_stop_hint
    assert "Nemotron" not in auto_stop_hint

    checkbox = dialog.model_speech_detection_checkbox
    assert checkbox.isEnabled()
    assert checkbox.isChecked()
    assert checkbox.text() == "Skip silence inside the recording (Whisper, Nemotron)"
    hint = dialog.model_speech_detection_hint_label.text()
    assert "skip silent stretches during transcription" in hint
    assert "Other models ignore this option." in hint


# --- 2. "Never download models" ---------------------------------------------


def test_never_download_models_says_what_it_does_not_do(make_dialog) -> None:
    dialog = make_dialog()
    assert dialog.offline_mode_checkbox.text() == (
        f"{config.NEVER_DOWNLOAD_LABEL} (use only those on disk)"
    )
    hint = dialog.offline_mode_hint_label.text().lower()
    assert "cloud" in hint
    assert "update" in hint


# --- 8. Names ---------------------------------------------------------------


def test_the_archive_checkbox_is_quoted_by_its_label(make_dialog) -> None:
    dialog = make_dialog()
    tooltip = dialog.import_open_recordings_button.toolTip()
    assert dialog.save_all_recordings_checkbox.text() in tooltip
    assert "Save all recordings" not in tooltip
    assert "kept_*.wav" in tooltip


def test_import_opens_the_local_folder_when_archiving_is_off(make_dialog, monkeypatch):
    dialog = make_dialog()
    requests = []
    monkeypatch.setattr(
        dialog,
        "_open_recordings_dir",
        lambda *, local_only: requests.append(local_only),
    )
    for enabled in (False, True):
        dialog.save_all_recordings_checkbox.setChecked(enabled)
        dialog.import_open_recordings_button.click()
    assert requests == [True, False]


def test_the_history_limit_is_named_the_same_everywhere(make_dialog) -> None:
    from stt_app.history_ui_actions import HISTORY_LIMIT_LABEL

    dialog = make_dialog()
    audio_tab = dialog.tabs.widget(2)
    texts = " ".join(
        [
            widget.toolTip()
            for widget in audio_tab.findChildren(QtWidgets.QWidget)
            if widget.toolTip()
        ]
    )
    assert "History Size" not in texts
    assert HISTORY_LIMIT_LABEL in texts


def test_the_import_tab_calls_the_choice_a_service_everywhere(make_dialog) -> None:
    dialog = make_dialog()
    page = dialog._import_tab
    labels = {label.text() for label in page.findChildren(QtWidgets.QLabel)}
    assert "Import Service" in labels
    dialog._selected_import_file_path = "x.mp3"
    dialog.import_engine_combo.setCurrentIndex(
        dialog.import_engine_combo.findData("meta")
    )
    note = dialog.import_engine_note.text()
    assert "takes WAV files only" in note
    assert "engine" not in note.lower()
    assert "service" in note.lower()


# --- 9. Where overlay opacity and always-on-top are changed ------------------


def test_the_display_group_says_where_opacity_and_pinning_are_changed(
    make_dialog,
) -> None:
    note = make_dialog().display_overlay_note_label.text()
    assert "opacity" in note.lower()
    assert PIN_BUTTON_PINNED_TEXT in note
    assert PIN_BUTTON_FLOATING_TEXT in note


def test_the_display_note_is_on_screen_in_the_hotkeys_and_display_tab(
    make_dialog,
) -> None:
    """The text alone stays green when the row that shows it is removed."""
    dialog = make_dialog()
    dialog.show()
    index = next(
        i
        for i in range(dialog.tabs.count())
        if dialog.tabs.tabText(i) == "Hotkeys && Display"
    )
    dialog.tabs.setCurrentIndex(index)
    QtWidgets.QApplication.processEvents()
    note = dialog.display_overlay_note_label
    assert dialog.tabs.widget(index).isAncestorOf(note)
    assert note.isVisible()
    assert note.height() > 0
    assert note.width() > 0
    assert _group_title_of(note) == "Display"


# --- 10. Model folder -------------------------------------------------------


def test_the_model_folder_shows_the_real_default_as_its_placeholder(
    make_dialog,
) -> None:
    from stt_app.transcriber.local_webgpu_asr import default_hf_cache_dir

    dialog = make_dialog()
    assert default_hf_cache_dir() in dialog.model_dir_edit.placeholderText()
    assert dialog.model_dir_hint_label.text()
    assert "Dir" not in dialog.model_dir_hint_label.text()


# --- 12. "While Busy" sits where its effect is -------------------------------


def _group_title_of(widget: QtWidgets.QWidget) -> str:
    parent = widget.parentWidget()
    while parent is not None and not isinstance(parent, QtWidgets.QGroupBox):
        parent = parent.parentWidget()
    return parent.title() if parent is not None else ""


def test_while_busy_is_in_the_text_insertion_group(make_dialog) -> None:
    dialog = make_dialog()
    assert _group_title_of(dialog.concurrent_mode_combo) == "Text Insertion"
    assert _group_title_of(dialog.paste_mode_combo) == "Text Insertion"
    assert _group_title_of(dialog.engine_combo) == "Engine && Mode"


# --- 6. Defaults are shown where they are changed ---------------------------

_DEFAULT_MARK = "(default)"


def _marked(combo: QtWidgets.QComboBox) -> list[str]:
    return [
        combo.itemText(i)
        for i in range(combo.count())
        if _DEFAULT_MARK in combo.itemText(i)
    ]


@pytest.mark.parametrize(
    ("attribute", "default_value"),
    [
        ("mode_combo", config.DEFAULT_MODE),
        ("engine_combo", config.DEFAULT_ENGINE),
        ("model_combo", config.DEFAULT_MODEL_SIZE),
        ("language_combo", config.DEFAULT_LANGUAGE_MODE),
        ("concurrent_mode_combo", config.DEFAULT_CONCURRENT_TRANSCRIPTION_MODE),
        ("paste_mode_combo", config.DEFAULT_PASTE_MODE),
        ("insert_target_combo", config.DEFAULT_INSERT_TARGET),
        ("overlay_corner_combo", config.DEFAULT_OVERLAY_CORNER),
        ("start_beep_tone_combo", config.DEFAULT_START_BEEP_TONE),
        ("completion_beep_tone_combo", config.DEFAULT_COMPLETION_BEEP_TONE),
        ("local_onnx_device_combo", config.DEFAULT_LOCAL_ONNX_DEVICE),
        ("history_timezone_combo", config.DEFAULT_DISPLAY_TIMEZONE),
    ],
)
def test_exactly_the_default_entry_of_a_choice_says_so(
    make_dialog, attribute: str, default_value: str
) -> None:
    dialog = make_dialog()
    combo = getattr(dialog, attribute)
    index = combo.findData(default_value)
    assert index >= 0, attribute
    assert combo.itemText(index).endswith(_DEFAULT_MARK), combo.itemText(index)
    assert _marked(combo) == [combo.itemText(index)]


def test_the_remote_model_picker_marks_the_engines_default_model(make_dialog) -> None:
    from stt_app.settings_dialog_helpers import _REMOTE_MODEL_DEFAULTS

    dialog = make_dialog()
    checked = 0
    for engine, default_model in _REMOTE_MODEL_DEFAULTS.items():
        if engine in config.REMOTE_MODEL_ROSTERS:
            index = dialog.engine_combo.findData(engine)
            if index < 0:
                continue
            dialog.engine_combo.setCurrentIndex(index)
            combo = dialog.remote_model_combo
            position = combo.findData(default_model)
            if position < 0 or not default_model:
                continue
            assert combo.itemText(position).endswith(_DEFAULT_MARK), engine
            assert len(_marked(combo)) == 1, engine
            checked += 1
    assert checked >= 5


def test_the_default_mark_never_widens_a_pickers_minimum_width(make_dialog) -> None:
    """A combo's minimum follows its longest entry: the mark on that entry
    raised the Transcription tab's content minimum from 909 to 982 px at 13.5 pt
    and left 6 px before a sideways scroll bar. The minimum must be what the
    entries need without the mark."""
    from stt_app.settings_dialog_helpers import without_default_mark

    dialog = make_dialog()
    dialog.show()
    QtWidgets.QApplication.processEvents()
    checked = 0
    # The Providers tab's region pickers spell "(default)" in their own labels
    # (round 41 did not touch them); every other tab's marks come from
    # `mark_default_choice`.
    combos = [
        combo
        for index in range(dialog.tabs.count())
        if dialog.tabs.tabText(index) != "Providers"
        for combo in dialog.tabs.widget(index).findChildren(QtWidgets.QComboBox)
    ]
    for combo in combos:
        texts = [combo.itemText(i) for i in range(combo.count())]
        if not any(text.endswith(_DEFAULT_MARK) for text in texts):
            continue
        # What the layout uses: an explicit minimum overrides the hint.
        effective = combo.minimumWidth() or combo.minimumSizeHint().width()
        # The same picker with the marks taken off and no pinned minimum.
        for index, text in enumerate(texts):
            combo.setItemText(index, without_default_mark(text))
        combo.setMinimumWidth(0)
        without_marks = combo.minimumSizeHint().width()
        assert effective <= without_marks, (
            combo.objectName() or texts[:1],
            effective,
            without_marks,
        )
        checked += 1
    assert checked >= 8


def test_no_roster_caption_says_default_besides_the_uniform_mark(make_dialog) -> None:
    """One statement per entry: "(current default)" in a caption plus the mark
    read "nova-3 (current default) (default)"."""
    from stt_app.settings_dialog_helpers import _REMOTE_MODEL_LABELS

    assert [
        model for model, label in _REMOTE_MODEL_LABELS.items() if "default" in label
    ] == []
    dialog = make_dialog()
    for engine in config.REMOTE_MODEL_ROSTERS:
        index = dialog.engine_combo.findData(engine)
        if index < 0:
            continue
        dialog.engine_combo.setCurrentIndex(index)
        for position in range(dialog.remote_model_combo.count()):
            text = dialog.remote_model_combo.itemText(position)
            assert text.lower().count("default") <= 1, text


def test_typing_a_default_entrys_caption_without_the_mark_selects_it(
    make_dialog,
) -> None:
    """The editable model field compares typed text with the entries' captions,
    which now end in the mark; the caption as the user sees it without the
    mark is still that entry, never a model id of its own."""
    from stt_app.settings_dialog_helpers import _REMOTE_MODEL_DEFAULTS

    dialog = make_dialog()
    checked = 0
    for engine, default_model in _REMOTE_MODEL_DEFAULTS.items():
        index = dialog.engine_combo.findData(engine)
        if engine not in config.REMOTE_MODEL_ROSTERS or index < 0:
            continue
        dialog.engine_combo.setCurrentIndex(index)
        combo = dialog.remote_model_combo
        position = combo.findData(default_model)
        if position < 0:
            continue
        caption = combo.itemText(position)
        assert caption.endswith(_DEFAULT_MARK)
        bare = caption[: -len(_DEFAULT_MARK)].strip()
        dialog._on_model_text_edited(bare)
        assert dialog._remote_model_values[engine] == default_model, (engine, bare)
        checked += 1
    assert checked >= 5


def test_the_default_mark_follows_a_mode_change_of_the_label(make_dialog) -> None:
    """The Mode labels are rewritten on every engine or model change."""
    dialog = make_dialog()
    _select_engine(dialog, "local", "nemotron-3.5-asr-streaming-0.6b-int4")
    assert _marked(dialog.mode_combo) == [
        dialog.mode_combo.itemText(dialog.mode_combo.findData(config.DEFAULT_MODE))
    ]
    _select_engine(dialog, "openai")
    assert len(_marked(dialog.mode_combo)) == 1


def test_numbers_and_hotkeys_name_their_default_in_the_hint(make_dialog) -> None:
    dialog = make_dialog()
    assert config.DEFAULT_HOTKEY in dialog.hotkey_hint_label.text()
    assert config.DEFAULT_CANCEL_HOTKEY in dialog.cancel_hotkey_hint_label.text()
    assert (
        config.DEFAULT_SHOW_OVERLAY_HOTKEY
        in dialog.show_overlay_hotkey_hint_label.text()
    )
    assert config.DEFAULT_REPASTE_HOTKEY == ""
    assert "off by default" in dialog.repaste_hotkey_hint_label.text().lower()
    vad_default = f"{config.DEFAULT_VAD_ENERGY_THRESHOLD:.3f}"
    assert vad_default in dialog.vad_threshold_hint_label.text()
    gate_default = f"{config.DEFAULT_SILENCE_GATE_THRESHOLD:.4f}"
    assert gate_default in dialog.silence_threshold_hint_label.text()
    assert str(config.DEFAULT_RECORDINGS_MAX_COUNT) in (
        dialog.recordings_max_hint_label.text()
    )
    assert (
        str(config.DEFAULT_HISTORY_MAX_ITEMS) in dialog.history_limit_hint_label.text()
    )


def test_the_vad_threshold_names_its_default_while_greyed_out_too(
    make_dialog,
) -> None:
    dialog = make_dialog()
    assert not dialog.vad_checkbox.isChecked()
    text = dialog.vad_threshold_hint_label.text()
    assert "auto-stop is on" in text
    assert f"{config.DEFAULT_VAD_ENERGY_THRESHOLD:.3f}" in text


# --- 11. One case for option labels ------------------------------------------

_SMALL_WORDS = {"into", "for", "of", "and", "the", "a", "to"}


def _is_title_case(label: str) -> bool:
    words = label.replace("&&", "&").split()
    for position, word in enumerate(words):
        if position and word.lower() in _SMALL_WORDS:
            continue
        if word == "&":
            continue
        if not word[0].isupper():
            return False
    return True


def test_option_labels_use_one_case(make_dialog) -> None:
    dialog = make_dialog()
    labels: list[str] = []
    for index in range(4):  # Transcription, Hotkeys, Audio, Models
        page = dialog.tabs.widget(index)
        for form in page.findChildren(QtWidgets.QFormLayout):
            for row in range(form.rowCount()):
                item = form.itemAt(row, QtWidgets.QFormLayout.LabelRole)
                widget = item.widget() if item is not None else None
                if isinstance(widget, QtWidgets.QLabel) and widget.text().strip():
                    labels.append(widget.text().strip())
    assert len(labels) >= 15
    offenders = [label for label in labels if not _is_title_case(label)]
    assert offenders == []
    for expected in (
        "Recording Hotkey",
        "While Busy",
        "Personal Corrections",
        "Model Folder",
    ):
        assert expected in labels, expected
