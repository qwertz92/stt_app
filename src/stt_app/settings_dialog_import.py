"""Settings dialog: importtab mixin (split from settings_dialog.py)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .app_paths import default_recordings_dir, recordings_dir
from .clipboard_copy import copy_text
from .config import (
    DEFAULT_ENGINE,
    DEFAULT_LANGUAGE_MODE,
    LANGUAGE_MODE_LABELS,
    VALID_ENGINES,
)
from .dialog_style import styled_message_box
from .last_recording_store import SELECTED_RECORDING_UNAVAILABLE
from .settings_dialog_helpers import (
    _THREAD_START_ERRORS,
    _emit_background_signal,
    _set_transcriber_progress_callback,
    _WheelPassthroughComboBox,
    exception_reason,
    fill_engine_combo,
)
from .settings_store import AppSettings
from .transcript_history import split_unsaved_transcript
from .ui_feedback import set_button_feedback_state


class _ImportTabMixin:
    _HISTORY_IMPORT_BUSY_TEXT = (
        "Wait for the current import to finish before loading another recording."
    )

    def _build_import_tab(self) -> None:
        tab, content = self._create_scroll_tab()
        self._import_tab = tab
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        import_box = QtWidgets.QGroupBox("Import Audio File")
        import_box.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )
        import_layout = QtWidgets.QVBoxLayout(import_box)

        import_controls = QtWidgets.QWidget()
        import_controls_layout = QtWidgets.QVBoxLayout(import_controls)
        import_controls_layout.setContentsMargins(0, 0, 0, 0)
        import_controls_layout.setSpacing(6)

        import_hint = QtWidgets.QLabel(
            "Transcribe an existing audio file and select the transcription service "
            "and model directly here (useful after failures or for external recordings)."
        )
        import_hint.setWordWrap(True)
        self._style_note_label(import_hint)
        import_controls_layout.addWidget(import_hint)

        self.import_engine_combo = _WheelPassthroughComboBox()
        fill_engine_combo(self.import_engine_combo, VALID_ENGINES)
        self.import_engine_note = QtWidgets.QLabel("")
        self.import_engine_note.setWordWrap(True)
        self._style_note_label(self.import_engine_note)
        self.import_engine_combo.currentIndexChanged.connect(
            self._on_import_engine_changed
        )
        import_controls_layout.addWidget(QtWidgets.QLabel("Import Service"))
        import_controls_layout.addWidget(self.import_engine_combo)
        import_controls_layout.addWidget(self.import_engine_note)

        self.import_model_combo = _WheelPassthroughComboBox()
        self.import_model_combo.currentIndexChanged.connect(
            self._on_import_model_changed
        )
        import_controls_layout.addWidget(QtWidgets.QLabel("Import Model"))
        import_controls_layout.addWidget(self.import_model_combo)

        self.import_language_combo = _WheelPassthroughComboBox()
        self.import_language_note = QtWidgets.QLabel(
            "Service, model and language apply only to this imported file; "
            "the Transcription tab keeps its own."
        )
        self.import_language_note.setWordWrap(True)
        self._style_note_label(self.import_language_note)
        self.import_language_combo.currentIndexChanged.connect(
            self._on_import_language_changed
        )
        import_controls_layout.addWidget(QtWidgets.QLabel("Import Language"))
        import_controls_layout.addWidget(self.import_language_combo)
        import_controls_layout.addWidget(self.import_language_note)

        import_buttons = QtWidgets.QHBoxLayout()
        self._configure_button_row(import_buttons)
        self.import_file_button = QtWidgets.QPushButton("Choose file...")
        self.import_file_button.clicked.connect(self._choose_import_file)
        self.import_last_recording_button = QtWidgets.QPushButton("Use last recording")
        self.import_last_recording_button.clicked.connect(
            self._select_last_recording_file
        )
        self.import_start_button = QtWidgets.QPushButton("Start transcription")
        self.import_start_button.setEnabled(False)
        self.import_start_button.clicked.connect(self._transcribe_selected_import_file)
        # "Use last recording" can resolve to the archive folder, so offer a way
        # to look inside it without hunting through AppData by hand.
        self.import_open_recordings_button = QtWidgets.QPushButton(
            "Open recordings folder"
        )
        self.import_open_recordings_button.setToolTip(
            f"With '{self.save_all_recordings_checkbox.text()}' enabled, open the archive.\n"
            "Otherwise open the local recordings folder. Quiet clips skipped by "
            "the silence gate can be kept there as kept_*.wav outside the archive limit."
        )
        self.import_open_recordings_button.clicked.connect(
            self._open_import_recordings_dir
        )
        import_buttons.addWidget(self.import_file_button)
        import_buttons.addWidget(self.import_last_recording_button)
        import_buttons.addWidget(self.import_open_recordings_button)
        import_buttons.addWidget(self.import_start_button)
        import_buttons.addStretch(1)
        import_controls_layout.addLayout(import_buttons)

        self.import_selected_file_label = QtWidgets.QLabel("No file selected.")
        self.import_selected_file_label.setWordWrap(True)
        self.import_selected_file_label.setStyleSheet("color: #555;")
        import_controls_layout.addWidget(self.import_selected_file_label)
        # Top-aligned: without it the splitter's spare height was shared out
        # between the rows, so showing or hiding the engine note moved the
        # service combo itself.
        import_controls_layout.addStretch(1)

        import_result = QtWidgets.QWidget()
        import_result_layout = QtWidgets.QVBoxLayout(import_result)
        import_result_layout.setContentsMargins(0, 0, 0, 0)
        import_result_layout.setSpacing(6)

        import_result_header = QtWidgets.QHBoxLayout()
        self._configure_button_row(import_result_header)
        import_result_header.addWidget(QtWidgets.QLabel("Result"))
        import_result_header.addStretch(1)
        self.import_copy_button = QtWidgets.QPushButton("Copy result")
        self.import_copy_button.setEnabled(False)
        self.import_copy_button.clicked.connect(self._copy_import_result)
        import_result_header.addWidget(self.import_copy_button)
        import_result_layout.addLayout(import_result_header)

        self.import_result_label = QtWidgets.QLabel("")
        self.import_result_label.setWordWrap(True)
        self.import_result_label.setTextInteractionFlags(
            QtCore.Qt.TextSelectableByMouse | QtCore.Qt.TextSelectableByKeyboard
        )
        import_result_layout.addWidget(self.import_result_label)

        self.import_result_text = QtWidgets.QPlainTextEdit()
        self.import_result_text.setReadOnly(True)
        self.import_result_text.setMinimumHeight(self.fontMetrics().height() * 12)
        self.import_result_text.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )
        import_result_layout.addWidget(self.import_result_text, 1)

        self.import_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.import_splitter.setChildrenCollapsible(False)
        self.import_splitter.addWidget(import_controls)
        self.import_splitter.addWidget(import_result)
        self.import_splitter.setStretchFactor(0, 0)
        self.import_splitter.setStretchFactor(1, 1)
        self.import_splitter.setSizes([320, 420])
        import_layout.addWidget(self.import_splitter, 1)

        self._selected_import_file_path = ""
        self._selected_import_recording_id: str | None = None
        self._import_file_dialog: QtWidgets.QFileDialog | None = None

        layout.addWidget(import_box, 1)
        self.tabs.addTab(tab, "Import Audio")

    def _browse_recordings_dir(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self,
            "Select recordings directory",
            self._effective_recordings_dir(),
        )
        if path:
            self.recordings_dir_edit.setText(path)

    def _open_import_recordings_dir(self) -> None:
        self._open_recordings_dir(
            local_only=not self.save_all_recordings_checkbox.isChecked()
        )

    def _recordings_folder_target(self, *, local_only: bool) -> str:
        return (
            str(default_recordings_dir())
            if local_only
            else self._effective_recordings_dir()
        )

    def _open_recordings_dir(self, *, local_only: bool = False) -> None:
        # Even finding the profile can fail before the mkdir attempt.
        target = "Recordings folder"
        try:
            target = self._recordings_folder_target(local_only=local_only)
            Path(target).mkdir(parents=True, exist_ok=True)
        except (OSError, ValueError) as exc:
            hint = (
                "Check access to the local recordings folder."
                if local_only
                else "Pick a different recordings directory in the Audio tab."
            )
            styled_message_box(
                icon=QtWidgets.QMessageBox.Warning,
                title="Recordings folder",
                text=f"This folder cannot be opened:\n{target}\n\n{exc}\n\n{hint}",
                buttons=QtWidgets.QMessageBox.Ok,
                default_button=QtWidgets.QMessageBox.Ok,
                parent=self,
            ).exec()
            return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(target))
        refresher = getattr(self._controller, "refresh_hotkey_registration", None)
        if callable(refresher):
            QtCore.QTimer.singleShot(500, refresher)

    def _effective_recordings_dir(self) -> str:
        return self._recordings_dir_compare_value(self.recordings_dir_edit.text())

    def _stored_recordings_dir(self) -> str:
        """What the *setting* holds: the field text, empty included.

        Not `_effective_recordings_dir`. That expands blank to the resolved
        default so a folder can be opened or created, which is right for those
        callers and wrong for persistence: storing the absolute path pins it,
        so it stops following the data folder the way the field's own
        placeholder promises -- and the state is one-way, because clearing the
        field and saving writes the same absolute path straight back.
        """
        return self.recordings_dir_edit.text().strip()

    @staticmethod
    def _recordings_dir_compare_value(value: str) -> str:
        text = str(value or "").strip()
        return text or str(default_recordings_dir())

    def _recordings_file_dialog_dir(self, *, local_only: bool = False) -> str:
        try:
            target = self._recordings_folder_target(local_only=local_only)
            Path(target).mkdir(parents=True, exist_ok=True)
        except (OSError, ValueError):
            try:
                local = default_recordings_dir()
            except OSError:
                # Leave the initial folder to Qt if even profile lookup fails.
                return ""
            try:
                return str(recordings_dir())
            except OSError:
                return str(local.parent)
        return target

    def _import_file_dialog_dir(self) -> str:
        selected = str(self._selected_import_file_path or "").strip()
        if selected:
            parent = Path(selected).parent
            try:
                if parent.is_dir():
                    return str(parent)
            except OSError:
                # The previously selected volume is no longer accessible.
                pass
        return self._recordings_file_dialog_dir(
            local_only=not self.save_all_recordings_checkbox.isChecked()
        )

    def _archived_recordings_dir_for_selection(self) -> str | None:
        if not self.save_all_recordings_checkbox.isChecked():
            return None
        return self._effective_recordings_dir()

    def _copy_import_result(self) -> None:
        text = self.import_result_text.toPlainText()
        if not text or not copy_text(text):
            return
        self.import_copy_button.setText("Copied")
        set_button_feedback_state(self.import_copy_button, "success")
        self._import_copy_feedback_timer.start()

    def _reset_import_copy_feedback(self) -> None:
        self.import_copy_button.setText("Copy result")
        set_button_feedback_state(self.import_copy_button, None)

    def _set_selected_import_file(
        self, path: str, *, expected_recording_id: str | None = None
    ) -> None:
        if self._import_progress_started_at is not None:
            return
        selected = str(path or "").strip()
        self._selected_import_file_path = selected
        self._selected_import_recording_id = expected_recording_id
        # A path wider than the page is cut off at the label's edge (see
        # `_let_wrapped_labels_narrow`), and its end is the file name.
        self.import_selected_file_label.setToolTip(selected)
        if selected and Path(selected).is_file():
            self.import_selected_file_label.setText(f"Selected: {selected}")
            self.import_selected_file_label.setStyleSheet("color: #1b5e20;")
        elif selected:
            self.import_selected_file_label.setText(
                f"Selected file does not exist: {selected}"
            )
            self.import_selected_file_label.setStyleSheet("color: #b71c1c;")
        else:
            self.import_selected_file_label.setText("No file selected.")
            self.import_selected_file_label.setStyleSheet("color: #555;")
        # The status line and Start follow the file and the engine together
        # (Meta takes WAV only).
        self._update_import_engine_note()

    def _choose_import_file(self) -> None:
        if self._import_progress_started_at is not None:
            return
        if (
            self._import_file_dialog is not None
            and self._import_file_dialog.isVisible()
        ):
            self._import_file_dialog.raise_()
            self._import_file_dialog.activateWindow()
            return
        dialog = QtWidgets.QFileDialog(
            self,
            "Select audio file",
            self._import_file_dialog_dir(),
        )
        dialog.setNameFilter(
            "Audio files (*.wav *.mp3 *.m4a *.flac *.ogg *.opus *.webm);;All files (*)"
        )
        dialog.setFileMode(QtWidgets.QFileDialog.ExistingFile)
        dialog.setOption(QtWidgets.QFileDialog.DontUseNativeDialog, True)
        dialog.setModal(False)
        dialog.setWindowModality(QtCore.Qt.NonModal)
        available = dialog.screen().availableGeometry()
        target = QtCore.QSize(1000, 700).boundedTo(
            QtCore.QSize(
                max(720, available.width() - 80),
                max(500, available.height() - 80),
            )
        )
        dialog.setMinimumSize(720, 500)
        dialog.resize(target)
        dialog.fileSelected.connect(self._on_import_file_selected)
        dialog.finished.connect(self._on_import_file_dialog_finished)
        self._import_file_dialog = dialog
        dialog.show()

    def _on_import_file_selected(self, path: str) -> None:
        if self._import_progress_started_at is not None:
            return
        error = SELECTED_RECORDING_UNAVAILABLE
        try:
            selection = self._last_recording_store.select_audio_file(path)
        except OSError as exc:
            selection = None
            error = f"The last recording could not be read: {exc}"
        if selection is None:
            self._set_selected_import_file("")
            self.import_result_label.setText(error)
            self.import_result_label.setStyleSheet("color: #b71c1c;")
            return
        self._set_selected_import_file(
            path, expected_recording_id=selection.recording_id
        )

    def _on_import_file_dialog_finished(self, _result: int) -> None:
        if self._import_file_dialog is not None:
            self._import_file_dialog.deleteLater()
            self._import_file_dialog = None

    def _close_import_file_dialog(self) -> None:
        if self._import_file_dialog is not None:
            self._import_file_dialog.reject()

    def _select_last_recording_file(self) -> bool:
        if self._import_progress_started_at is not None:
            return False
        error = "No last recording is currently available."
        try:
            selection = self._last_recording_store.selectable_recording(
                self._archived_recordings_dir_for_selection()
            )
        except OSError as exc:
            error = f"The last recording could not be read: {exc}"
            selection = None
        if selection is None:
            self.import_result_label.setText(error)
            self.import_result_label.setStyleSheet("color: #b71c1c;")
            self.import_result_text.clear()
            self.import_copy_button.setEnabled(False)
            self._reset_import_copy_feedback()
            return False
        self._close_import_file_dialog()
        self._set_selected_import_file(
            str(selection.path), expected_recording_id=selection.recording_id
        )
        language_note = self._preselect_recorded_import_language(
            selection.language_mode
        )
        self.import_result_label.setText(
            " ".join(
                part
                for part in (
                    "Last recording loaded.",
                    language_note,
                    "Choose a service and start transcription.",
                )
                if part
            )
        )
        self.import_result_label.setStyleSheet("color: #555;")
        return True

    def _preselect_recorded_import_language(self, recorded: str) -> str:
        """Start the Import language from the one the last recording was made
        in (owner decision 2026-10-17), so that correcting a wrong language is
        "open Import, change the language, transcribe".

        Only a managed recording knows its language (an archived file's name
        carries none), only when the selected import model offers it, and
        never over a language the user picked on this tab since the dialog
        was populated. Returns the sentence the status line adds, "" when
        there is nothing to say.
        """
        if self._import_language_chosen or not recorded:
            return ""
        label = LANGUAGE_MODE_LABELS.get(recorded, recorded)
        _key, offered = self._import_language_scope()
        if recorded not in offered:
            return (
                f"Its recorded language ({label}) is not offered by the selected "
                "model, so the language stays as chosen."
            )
        self._update_import_language_selector(preferred_mode=recorded)
        return f"Its recorded language ({label}) is selected."

    def _transcribe_selected_import_file(self) -> None:
        path = self._selected_import_file_path
        if not path:
            self.import_result_label.setText("Select a file first.")
            self.import_result_label.setStyleSheet("color: #b71c1c;")
            return
        expected_recording_id = self._selected_import_recording_id
        if expected_recording_id is None and not Path(path).is_file():
            self.import_result_label.setText(f"Selected file no longer exists: {path}")
            self.import_result_label.setStyleSheet("color: #b71c1c;")
            self._refresh_import_start_button()
            return
        self._start_import_transcription(
            path, expected_recording_id=expected_recording_id
        )

    def _start_import_transcription(
        self, path: str, *, expected_recording_id: str | None = None
    ) -> None:
        if self._import_progress_started_at is not None:
            return
        # A monotonic clock, not the wall clock: this measures how long the
        # transcription has been running, and a DST change or an NTP correction
        # in the middle of a long import would otherwise jump the counter or
        # make it negative.
        self._import_progress_started_at = time.monotonic()
        self._close_import_file_dialog()
        self._set_import_progress("Preparing transcription...")
        self.import_result_label.setStyleSheet("color: #555;")
        self.import_result_text.clear()
        self.import_copy_button.setEnabled(False)
        self._reset_import_copy_feedback()
        self.import_file_button.setEnabled(False)
        self.import_last_recording_button.setEnabled(False)
        self.import_start_button.setEnabled(False)
        self.import_engine_combo.setEnabled(False)
        self.import_model_combo.setEnabled(False)
        self.import_language_combo.setEnabled(False)
        self._import_progress_timer.start()

        # Build settings on the GUI thread — widgets must not be accessed
        # from background threads.
        import_engine = str(self.import_engine_combo.currentData() or DEFAULT_ENGINE)
        import_model = str(self.import_model_combo.currentData() or "")
        import_language = str(
            self.import_language_combo.currentData() or DEFAULT_LANGUAGE_MODE
        )
        credential_issue = self._import_engine_credential_issue(import_engine)
        if credential_issue is not None:
            self._import_progress_timer.stop()
            self._import_progress_message = ""
            self._import_progress_started_at = None
            detail = f"Failed: {credential_issue}"
            if self._last_recording_store.is_managed_audio_path(path):
                detail = (
                    f"{detail} The last recording stays available. "
                    "Fix its settings on the Providers tab and try again."
                )
            self.import_result_label.setText(detail)
            self.import_result_label.setStyleSheet("color: #b71c1c;")
            self.import_result_text.setPlainText(detail)
            self.import_copy_button.setEnabled(bool(detail))
            self.import_file_button.setEnabled(True)
            self.import_last_recording_button.setEnabled(True)
            self._refresh_import_start_button()
            self.import_engine_combo.setEnabled(True)
            self.import_model_combo.setEnabled(True)
            self.import_language_combo.setEnabled(
                self.import_language_combo.count() > 1
            )
            return
        # Personal corrections take effect on Settings Save, even when an
        # import can use the current dialog's other options immediately.
        settings = replace(
            self._build_current_settings(
                engine_override=import_engine,
                model_override=import_model,
                language_override=import_language,
            ),
            personal_corrections=self._loaded_settings.personal_corrections,
        )

        def _run() -> None:
            def _progress(text: str) -> None:
                _emit_background_signal(
                    self,
                    "import_transcription_progress",
                    str(text),
                )

            try:
                if expected_recording_id is None:
                    _progress(
                        f"Sending audio to {self._provider_label(import_engine)}..."
                    )
                ok, text = self._transcribe_import_file(
                    path,
                    settings,
                    progress_callback=_progress,
                    expected_recording_id=expected_recording_id,
                )
            except Exception as exc:
                ok, text = False, str(exc)
            _emit_background_signal(
                self,
                "import_transcription_finished",
                bool(ok),
                str(text),
            )

        worker = threading.Thread(
            target=_run,
            name="stt_app_import_file_transcription",
            daemon=True,
        )
        # `Thread.start()` can raise `RuntimeError` when the interpreter
        # cannot create another thread. The busy marker is already set at
        # that point, and nothing clears it but the completion signal that
        # will never arrive -- so the dialog stays busy for the rest of the
        # session: the control stays disabled and `reload_from_store` is
        # deferred forever, silently.
        try:
            worker.start()
        except _THREAD_START_ERRORS as exc:
            self._finish_import_transcription(
                False, f"Could not start the transcription: {exception_reason(exc)}"
            )

    def _set_import_progress(self, text: str) -> None:
        self._import_progress_message = str(text or "").strip()
        self._refresh_import_progress_label()

    def _refresh_import_progress_label(self) -> None:
        message = self._import_progress_message.strip()
        if not message:
            return
        if self._import_progress_started_at is None:
            self.import_result_label.setText(message)
            return
        elapsed = int(time.monotonic() - self._import_progress_started_at)
        self.import_result_label.setText(f"{message} ({elapsed}s)")

    def _on_import_transcription_progress(self, text: str) -> None:
        self._set_import_progress(text)

    def _transcribe_import_file(
        self,
        path: str,
        settings: AppSettings,
        progress_callback: Callable[[str], None] | None = None,
        *,
        expected_recording_id: str | None = None,
    ) -> tuple[bool, str]:
        from .transcriber import create_transcriber

        if self._controller is not None:
            options = {}
            if progress_callback is not None:
                options["progress_callback"] = progress_callback
            if expected_recording_id is not None:
                options["expected_recording_id"] = expected_recording_id
            return self._controller.transcribe_audio_file(
                path, settings_override=settings, **options
            )

        audio_source: str | bytes = path
        if expected_recording_id is not None:
            snapshot = self._last_recording_store.snapshot_managed_recording(
                path, expected_recording_id=expected_recording_id
            )
            if snapshot is None:
                return False, SELECTED_RECORDING_UNAVAILABLE
            audio_source = snapshot.audio_bytes
        transcriber = create_transcriber(settings, secret_store=self._secret_store)
        try:
            if progress_callback is not None:
                _set_transcriber_progress_callback(transcriber, progress_callback)
            text = transcriber.transcribe_batch(audio_source)
        finally:
            if hasattr(transcriber, "close"):
                try:
                    transcriber.close()
                except Exception:
                    logger = getattr(self, "_settings_perf_logger", None)
                    if logger is not None:
                        logger.exception(
                            "Failed to close imported-transcription runtime"
                        )
        return True, str(text or "").strip()

    def _finish_import_transcription(self, ok: bool, text: str) -> None:
        self._import_progress_timer.stop()
        self._import_progress_message = ""
        self._import_progress_started_at = None
        if self.history_status_label.text() == self._HISTORY_IMPORT_BUSY_TEXT:
            self._set_history_status("")
        self.import_file_button.setEnabled(True)
        self.import_last_recording_button.setEnabled(True)
        # Redraws the selected-file line, the engine note and Start together: a
        # file that vanished during the import turns Start off, and the line
        # beside it then says why ("Selected file does not exist").
        if not ok and text == SELECTED_RECORDING_UNAVAILABLE:
            self._set_selected_import_file("")
        else:
            self._set_selected_import_file(
                self._selected_import_file_path,
                expected_recording_id=self._selected_import_recording_id,
            )
        self.import_engine_combo.setEnabled(True)
        self.import_model_combo.setEnabled(True)
        self.import_language_combo.setEnabled(self.import_language_combo.count() > 1)
        if ok:
            self.import_result_label.setText("Transcription finished.")
            self.import_result_label.setStyleSheet("color: #1b5e20;")
            self.import_result_text.setPlainText(text)
            self.import_copy_button.setEnabled(bool(text))
            self._reset_import_copy_feedback()
            self._refresh_history_list(force=True)
            return
        # A transcript history refused: the result area holds the transcript,
        # the label the reason -- no settings to fix there.
        reason, transcript = split_unsaved_transcript(text)
        detail = f"Failed: {reason}"
        if self._last_recording_store.is_managed_audio_path(
            self._selected_import_file_path
        ):
            detail = f"{detail} The last recording remains available."
            if not transcript:
                detail = f"{detail} Fix the settings and try again."
        result = transcript or detail
        self.import_result_label.setText(detail)
        self.import_result_label.setStyleSheet("color: #b71c1c;")
        self.import_result_text.setPlainText(result)
        self.import_copy_button.setEnabled(bool(result))
        self._reset_import_copy_feedback()
