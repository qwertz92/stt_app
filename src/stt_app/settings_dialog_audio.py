"""Settings dialog: Audio tab mixin (split from the Transcription tab).

Hosts the set-and-forget capture setup — microphone selection, warm stream,
VAD, silence gate, start/completion tones, and recording retention — so the
Transcription tab stays focused on what changes during daily dictation
(engine, model, language, mode, insertion).

The mixin and its attributes keep the names they were split out under; only
the visible tab titles were shortened.
"""

from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from . import audio_devices
from .app_paths import debug_audio_path, default_recordings_dir
from .config import (
    DEFAULT_COMPLETION_BEEP_TONE,
    DEFAULT_RECORDINGS_MAX_COUNT,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    DEFAULT_START_BEEP_TONE,
    DEFAULT_VAD_ENERGY_THRESHOLD,
    RECORDINGS_MAX_COUNT_CEILING,
    RECORDINGS_MAX_COUNT_UNLIMITED,
    SILENCE_GATE_THRESHOLD_MAX,
    SILENCE_GATE_THRESHOLD_MIN,
    VAD_ENERGY_THRESHOLD_MAX,
    VAD_ENERGY_THRESHOLD_MIN,
    VAD_MAX_SILENCE_MS,
    VALID_START_BEEP_TONES,
)
from .history_ui_actions import HISTORY_LIMIT_LABEL
from .settings_dialog_helpers import (
    _INLINE_FIELD_BUTTON_SPACING_PX,
    _START_BEEP_TONE_LABELS,
    _WheelPassthroughComboBox,
    _WheelPassthroughDoubleSpinBox,
    _WheelPassthroughSpinBox,
    mark_default_choice,
    unlabelled_row_label,
)

# The defaults come from `config`, formatted as the spin box shows them.
_VAD_THRESHOLD_DEFAULT = f"Default: {DEFAULT_VAD_ENERGY_THRESHOLD:.3f}."
_VAD_THRESHOLD_ADVICE = "Lower values let auto-stop detect quieter speech."
_VAD_THRESHOLD_HINT = f"{_VAD_THRESHOLD_ADVICE} {_VAD_THRESHOLD_DEFAULT}"
_VAD_THRESHOLD_REASON = "Used only while auto-stop is on. " + _VAD_THRESHOLD_DEFAULT


class _AudioTabMixin:
    def _build_audio_tab(self) -> None:
        """Build the Audio tab.

        Must run after ``_build_general_tab`` and ``_build_hotkeys_tab``: it
        applies the shared form label column across all three tabs so fields
        stay aligned when switching.
        """
        tab, content = self._create_scroll_tab()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        # --- Audio / VAD section ---
        audio_box, audio_form = self._general_form_box("Audio && Voice Detection")

        self.microphone_combo = _WheelPassthroughComboBox()
        self.microphone_combo.setToolTip(
            "Which microphone recordings use. 'System default' follows the "
            "Windows default input device at every recording start."
        )
        self.microphone_refresh_button = QtWidgets.QPushButton("Refresh")
        self.microphone_refresh_button.setToolTip(
            "Re-scan connected microphones. The list also updates "
            "automatically when devices are connected or removed."
        )
        self.microphone_refresh_button.clicked.connect(
            self._on_microphone_refresh_clicked
        )
        self._match_field_button_height(
            self.microphone_combo,
            self.microphone_refresh_button,
        )
        microphone_row = QtWidgets.QWidget()
        microphone_row_layout = QtWidgets.QHBoxLayout(microphone_row)
        microphone_row_layout.setContentsMargins(0, 0, 0, 0)
        microphone_row_layout.setSpacing(_INLINE_FIELD_BUTTON_SPACING_PX)
        microphone_row_layout.addWidget(self.microphone_combo, 1)
        microphone_row_layout.addWidget(self.microphone_refresh_button, 0)
        microphone_hint = QtWidgets.QLabel(
            "System default follows the Windows default microphone, also for "
            "the warm stream. A selected microphone that is not connected "
            "fails the recording instead of silently using another device."
        )
        microphone_hint.setWordWrap(True)
        self._style_field_hint_label(microphone_hint)
        audio_form.addRow(
            "Microphone",
            self._field_with_hint(microphone_row, microphone_hint),
        )
        # Dialog-owned so the delayed repopulate dies with the dialog instead
        # of firing into deleted Qt objects.
        self.keep_microphone_warm_checkbox = QtWidgets.QCheckBox(
            "Keep microphone warm for instant recording start"
        )
        self.keep_microphone_warm_checkbox.setToolTip(
            "Keeps one microphone stream open in the background so pressing "
            "the hotkey starts capturing immediately. Useful on machines "
            "where opening the microphone takes seconds and the first words "
            "get cut off."
        )
        self.keep_microphone_warm_hint_label = QtWidgets.QLabel(
            "The microphone stays open while the app runs, so Windows shows "
            "the microphone-in-use indicator permanently. Audio is discarded "
            "unless a recording is active."
        )
        self.keep_microphone_warm_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.keep_microphone_warm_hint_label)
        audio_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                self.keep_microphone_warm_checkbox,
                self.keep_microphone_warm_hint_label,
            ),
        )

        self.vad_checkbox = QtWidgets.QCheckBox("Enable energy-based auto-stop")
        # The pause is a constant, not a setting: "the configured silence
        # period" sent the user looking for a field that does not exist.
        self.vad_hint_label = QtWidgets.QLabel(
            "After speech starts, recording stops automatically after "
            f"{VAD_MAX_SILENCE_MS / 1000:g} s of silence. Default: Off."
        )
        self.vad_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.vad_hint_label)
        audio_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(self.vad_checkbox, self.vad_hint_label),
        )

        self.model_speech_detection_checkbox = QtWidgets.QCheckBox(
            "Skip silence inside the recording (Whisper, Nemotron)"
        )
        self.model_speech_detection_hint_label = QtWidgets.QLabel(
            "Whisper and Nemotron skip silent stretches during transcription. "
            "Other models ignore this option. Default: Off."
        )
        self.model_speech_detection_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.model_speech_detection_hint_label)
        audio_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                self.model_speech_detection_checkbox,
                self.model_speech_detection_hint_label,
            ),
        )

        self.vad_threshold_spin = _WheelPassthroughDoubleSpinBox()
        self.vad_threshold_spin.setDecimals(3)
        self.vad_threshold_spin.setSingleStep(0.002)
        self.vad_threshold_spin.setRange(
            VAD_ENERGY_THRESHOLD_MIN,
            VAD_ENERGY_THRESHOLD_MAX,
        )
        self.vad_threshold_spin.setValue(DEFAULT_VAD_ENERGY_THRESHOLD)
        self.vad_threshold_spin.setToolTip(_VAD_THRESHOLD_ADVICE)
        self.vad_threshold_hint_label = QtWidgets.QLabel(_VAD_THRESHOLD_HINT)
        self.vad_threshold_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.vad_threshold_hint_label)
        audio_form.addRow(
            "Auto-Stop Level",
            self._field_with_hint(
                self.vad_threshold_spin, self.vad_threshold_hint_label
            ),
        )

        self.silence_gate_checkbox = QtWidgets.QCheckBox(
            "Skip transcription when the recording is silent"
        )
        self.silence_gate_checkbox.setToolTip(
            "Speech models can hallucinate words from pure silence. When "
            "enabled, a recording whose loudest 100 ms window stays below "
            "the threshold is not transcribed at all; it is kept as the last "
            "recording for a manual retry."
        )
        # Batch only: `controller._silence_gate_blocks` runs when a batch
        # recording stops, level check first, then the Silero speech check.
        self.silence_gate_hint_label = QtWidgets.QLabel(
            "Batch mode only. A recording quieter than the level below, or in "
            "which the Silero speech check hears no speech, is skipped and "
            "kept for a manual retry (not if it has no signal at all). On by "
            "default: Cohere and Granite have no no-speech detection of "
            "their own."
        )
        self.silence_gate_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.silence_gate_hint_label)
        audio_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                self.silence_gate_checkbox, self.silence_gate_hint_label
            ),
        )

        self.silence_gate_threshold_spin = _WheelPassthroughDoubleSpinBox()
        self.silence_gate_threshold_spin.setDecimals(4)
        self.silence_gate_threshold_spin.setSingleStep(0.0005)
        self.silence_gate_threshold_spin.setRange(
            SILENCE_GATE_THRESHOLD_MIN,
            SILENCE_GATE_THRESHOLD_MAX,
        )
        self.silence_gate_threshold_spin.setValue(DEFAULT_SILENCE_GATE_THRESHOLD)
        self.silence_gate_threshold_spin.setToolTip(
            "Volume below which a recording counts as silent. Lower value = "
            "more sensitive (whispers pass more easily). The measured level of "
            "every recording is written to the log (recording_peak_level)."
        )
        # Two readers (`docs/agents/settings-dialog.md`, "Round 41"): the gate
        # above, and -- gate on or off -- the judgement of an empty part of a
        # long recording sent to a cloud service (`transcribe_in_parts`).
        # Import and Retranscribe pick their own engine, so the second reader
        # is always one click away and the field is never greyed out.
        self.silence_threshold_hint_label = QtWidgets.QLabel(
            "Silent means the loudest tenth of a second stays below this level "
            "(1.0 is full volume; speech usually reads 0.0075 or more). Also "
            "used with the gate off, to judge the parts of a long cloud "
            "recording. "
            f"Default: {DEFAULT_SILENCE_GATE_THRESHOLD:.4f}."
        )
        self.silence_threshold_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.silence_threshold_hint_label)
        audio_form.addRow(
            "Silence Gate",
            self._field_with_hint(
                self.silence_gate_threshold_spin,
                self.silence_threshold_hint_label,
            ),
        )

        # Each tone picker sits beside the checkbox it belongs to: a greyed
        # picker next to an unticked "Play ... tone" says why without a line of
        # text, and the two rows each saved a label row and a hint (measured:
        # the tab's scroll range went from 41 px to none at 860x960).
        def _checkbox_with_tone_picker(
            checkbox: QtWidgets.QCheckBox,
            combo: _WheelPassthroughComboBox,
            default_tone: str,
        ) -> QtWidgets.QWidget:
            for value in VALID_START_BEEP_TONES:
                combo.addItem(_START_BEEP_TONE_LABELS.get(value, value), value)
            combo.setToolTip("Tone to play")
            mark_default_choice(combo, default_tone)
            row = QtWidgets.QWidget()
            row_layout = QtWidgets.QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(12)
            row_layout.addWidget(checkbox)
            row_layout.addWidget(combo)
            row_layout.addStretch(1)
            return row

        self.start_beep_checkbox = QtWidgets.QCheckBox("Play start tone on recording")
        self.start_beep_tone_combo = _WheelPassthroughComboBox()
        audio_form.addRow(
            unlabelled_row_label(),
            _checkbox_with_tone_picker(
                self.start_beep_checkbox,
                self.start_beep_tone_combo,
                DEFAULT_START_BEEP_TONE,
            ),
        )

        self.completion_beep_checkbox = QtWidgets.QCheckBox(
            "Play completion tone after text insertion"
        )
        self.completion_beep_checkbox.setToolTip(
            "Plays a tone when a finished transcript was inserted into its "
            "target window (batch, queued background, and re-paste inserts)."
        )
        completion_beep_hint = QtWidgets.QLabel(
            "Useful with queued or background inserts, where text can arrive "
            "while you are working elsewhere. Live streaming inserts stay "
            "silent."
        )
        completion_beep_hint.setWordWrap(True)
        self._style_field_hint_label(completion_beep_hint)
        self.completion_beep_tone_combo = _WheelPassthroughComboBox()
        audio_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                _checkbox_with_tone_picker(
                    self.completion_beep_checkbox,
                    self.completion_beep_tone_combo,
                    DEFAULT_COMPLETION_BEEP_TONE,
                ),
                completion_beep_hint,
            ),
        )

        # A value that is only read while its checkbox is on is greyed out
        # while it is off; enabled state never moves a row. The silence-gate
        # threshold is deliberately not linked: a remote recording split into
        # parts judges an empty part against it even with the gate switched
        # off (`factory._part_silence_threshold`).
        # The VAD and recordings hints turn into the reason; a tone picker is
        # beside its checkbox, which says it.
        def _link(checkbox, dependent, show_reason=None) -> None:
            def _apply(checked: bool) -> None:
                dependent.setEnabled(checked)
                if show_reason is not None:
                    show_reason(not checked)

            checkbox.toggled.connect(_apply)
            _apply(checkbox.isChecked())

        def _vad_reason(disabled: bool) -> None:
            self.vad_threshold_hint_label.setText(
                _VAD_THRESHOLD_REASON if disabled else _VAD_THRESHOLD_HINT
            )

        _link(self.vad_checkbox, self.vad_threshold_spin, _vad_reason)
        _link(self.start_beep_checkbox, self.start_beep_tone_combo)
        _link(self.completion_beep_checkbox, self.completion_beep_tone_combo)
        layout.addWidget(audio_box)

        # --- Recordings section ---
        recordings_box, recordings_form = self._general_form_box("Recordings")

        self.save_wav_checkbox = QtWidgets.QCheckBox(
            "Keep last recording after successful transcription"
        )
        self.save_wav_path_label = QtWidgets.QLabel(
            "The current recording is always preserved until transcription "
            f"finishes. When enabled, the latest recording remains at: {debug_audio_path()}"
        )
        self.save_wav_path_label.setWordWrap(True)
        self._style_field_hint_label(self.save_wav_path_label)
        recordings_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(self.save_wav_checkbox, self.save_wav_path_label),
        )

        self.save_all_recordings_checkbox = QtWidgets.QCheckBox(
            "Archive every recording to folder"
        )
        archive_recordings_hint = QtWidgets.QLabel(
            "Saves WAV files in the folder below. Skipped speech may be kept "
            "locally without a limit even when off."
        )
        archive_recordings_hint.setWordWrap(True)
        self._style_field_hint_label(archive_recordings_hint)
        recordings_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                self.save_all_recordings_checkbox,
                archive_recordings_hint,
            ),
        )

        self.recordings_dir_edit = QtWidgets.QLineEdit()
        self.recordings_dir_edit.setPlaceholderText(
            f"Leave empty for default ({default_recordings_dir()})"
        )
        self.recordings_dir_browse = QtWidgets.QPushButton("Browse...")
        # A minimum, not a fixed width: the caption needs 91 px at 13.5 pt.
        self.recordings_dir_browse.setMinimumWidth(80)
        self.recordings_dir_browse.clicked.connect(self._browse_recordings_dir)
        self.recordings_open_button = QtWidgets.QPushButton("Open Folder")
        self.recordings_open_button.clicked.connect(self._open_recordings_dir)
        self._match_field_button_height(
            self.recordings_dir_edit,
            self.recordings_dir_browse,
            self.recordings_open_button,
        )
        recordings_dir_layout = QtWidgets.QHBoxLayout()
        self._configure_button_row(
            recordings_dir_layout,
            spacing=_INLINE_FIELD_BUTTON_SPACING_PX,
        )
        recordings_dir_layout.addWidget(self.recordings_dir_edit, 1)
        recordings_dir_layout.addWidget(self.recordings_dir_browse)
        recordings_dir_layout.addWidget(self.recordings_open_button)
        recordings_form.addRow("Recordings Folder", recordings_dir_layout)

        self.recordings_max_spin = _WheelPassthroughSpinBox()
        self.recordings_max_spin.setRange(
            RECORDINGS_MAX_COUNT_UNLIMITED,
            RECORDINGS_MAX_COUNT_CEILING,
        )
        # Same wording as the two history limits so one Settings dialog does
        # not name the same idea two ways.
        self.recordings_max_spin.setSpecialValueText("Unlimited (0)")
        self.recordings_max_spin.setValue(DEFAULT_RECORDINGS_MAX_COUNT)
        self.recordings_max_spin.setToolTip(
            "Keep only the newest N archived recordings (recording_*.wav); 0 "
            "keeps every one. Never deleted automatically: copies kept because "
            "the gate skipped a quiet clip or part of a recording returned no "
            "text (kept_*.wav) and "
            "recordings not yet transcribed (unfinished recordings folder, "
            f"offered at startup). Independent of the {HISTORY_LIMIT_LABEL}: History entries "
            "whose archived audio was removed stay, but can no longer be "
            "retranscribed."
        )
        # D6 of 2026-11-24: the owner keeps 500 of each and could not tell
        # whether the two limits depend on each other. Corrected 2026-11-25:
        # the count covers the archive only (kept copies left it again). The
        # hint stays two lines so the Audio tab fits 860x960 without a
        # scrollbar; the folders and the History rule are in the tooltip.
        self.recordings_max_hint_label = QtWidgets.QLabel(self._recordings_max_hint())
        self.recordings_max_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.recordings_max_hint_label)
        recordings_form.addRow(
            "Keep Recordings",
            self._field_with_hint(
                self.recordings_max_spin,
                self.recordings_max_hint_label,
            ),
        )

        # The limit prunes only the archive (`controller._prune_recordings`,
        # run after an archived recording); the managed last recording kept
        # for Retry is a separate file it never counts. With the archive off
        # nothing is counted, so the field is greyed out and the hint says why.
        def _recordings_limit_applies(archiving: bool) -> None:
            self.recordings_max_spin.setEnabled(archiving)
            self.recordings_max_hint_label.setText(self._recordings_max_hint())

        self.save_all_recordings_checkbox.toggled.connect(_recordings_limit_applies)
        _recordings_limit_applies(self.save_all_recordings_checkbox.isChecked())
        layout.addWidget(recordings_box)

        layout.addStretch(1)
        # "Audio" alone: recording settings are audio settings, and the
        # shorter title keeps the eight-tab bar clear of scroll arrows.
        self.tabs.addTab(tab, "Audio")

        # One measured label column across General, Hotkeys & Display and
        # this tab keeps fields aligned when switching between the three
        # form tabs.
        self._apply_shared_form_label_width(
            (
                *self._general_forms,
                *self._hotkeys_forms,
                audio_form,
                recordings_form,
            )
        )

    def _recordings_max_hint(self) -> str:
        """The hint under "Keep Recordings": what the number does while the
        archive is on, the reason it is greyed out while it is off."""
        if not self.save_all_recordings_checkbox.isChecked():
            return (
                f'Used only while "{self.save_all_recordings_checkbox.text()}" is '
                "on: nothing is deleted while it is off, and files archived "
                "earlier stay. "
                f"Default: {DEFAULT_RECORDINGS_MAX_COUNT}."
            )
        return (
            "Oldest archived recordings go first; 0 = keep every recording. "
            "Kept copies and untranscribed audio are never deleted. "
            f"Default: {DEFAULT_RECORDINGS_MAX_COUNT}."
        )

    def _populate_microphone_combo(self, selected_name: str) -> None:
        """Fill the picker from `audio_devices.input_device_choices`, the
        list the overlay's microphone menu offers too."""
        combo = self.microphone_combo
        blocker = QtCore.QSignalBlocker(combo)
        combo.clear()
        for label, value in audio_devices.input_device_choices(selected_name).entries:
            combo.addItem(label, value)
        self._select_combo_data(combo, selected_name)
        del blocker

    def _on_microphone_refresh_clicked(self) -> None:
        self.audio_device_refresh_requested.emit()
        if self._controller is None:
            self.refresh_microphone_options()

    @QtCore.Slot()
    def refresh_microphone_options(self) -> None:
        self._populate_microphone_combo(str(self.microphone_combo.currentData() or ""))
