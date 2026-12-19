"""The startup notice for recordings an earlier session did not transcribe.

Lists every recording in the `UnfinishedRecordingStore` with when it was
recorded, how long it is and its size, and lets the user transcribe all or
some of them into history, reveal them in Explorer to listen first, delete
them, or keep the files and stop being asked. Revealing never closes the
notice: the owner listens to the files before deciding.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from PySide6 import QtCore, QtWidgets

from .app_icon import load_app_icon
from .clipboard_copy import copy_text
from .config import TRAY_REPASTE_ACTION_LABEL
from .dialog_style import apply_dialog_style, make_label_selectable, styled_message_box
from .history_audio import reveal_paths_in_file_manager
from .settings_dialog_helpers import (
    _THREAD_START_ERRORS,
    ElidingLabel,
    _emit_background_signal,
    exception_reason,
)
from .table_columns import TableColumns, table_cell_padding
from .transcript_history import (
    RecoveryAlreadyTranscribedError,
    RecoveryAudioLinkedError,
    split_unsaved_transcript,
)
from .ui_feedback import reserve_button_width_for_texts
from .unfinished_recordings import UnfinishedRecording, UnfinishedRecordingStore

_LOGGER = logging.getLogger(__name__)

TranscribeRecording = Callable[
    [UnfinishedRecording, Callable[[str], None] | None], "tuple[bool, str]"
]
# What to tell about the language a recording is transcribed in when it is not
# the one it was made in: (the language that runs, the recorded language the
# engine and model do not offer), both as the pickers spell them. None when
# there is nothing to tell.
LanguageNote = Callable[[UnfinishedRecording], "tuple[str, str] | None"]

_DIALOG_WIDTH = 680
_VISIBLE_ROWS = 6

_PENDING = "pending"
_QUEUED = "queued"
_RUNNING = "running"
_DONE = "done"
_FAILED = "failed"
_DELETED = "deleted"
_MOVED = "moved"
_LINKED = "linked"
# Rows an action can still take: not yet handled, or handled and failed.
_ACTIONABLE = (_PENDING, _FAILED)
# Rows nothing will be asked about again.
_RESOLVED = (_DONE, _DELETED, _MOVED, _LINKED)

_COLUMNS = ("Recorded", "Length", "Size", "Status")
_LATER_TEXT = "Ask again next start"
_CLOSE_TEXT = "Close"


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    total = round(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_size(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "unknown"
    if size_bytes < 1024:
        return f"{size_bytes} B"
    kilobytes = round(size_bytes / 1024)
    if kilobytes < 1024:
        return f"{kilobytes} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _language_fallback(
    language_note: LanguageNote, recording: UnfinishedRecording
) -> tuple[str, str]:
    """`language_note` for `recording`, ("", "") when there is none.

    Never raises: the note only describes the transcription, so one that
    cannot be worked out is logged and left out. Asked inside the
    transcription's own `try`, its exception became the row's failure and
    the audio was never sent."""
    try:
        return language_note(recording) or ("", "")
    except Exception:
        _LOGGER.exception(
            "The language note of an unfinished recording could not be worked "
            "out. recording_id=%s",
            recording.recording_id,
        )
        return "", ""


def _confirm_delete(parent: QtWidgets.QWidget, count: int) -> bool:
    noun = "this recording" if count == 1 else f"these {count} recordings"
    box = styled_message_box(
        icon=QtWidgets.QMessageBox.Warning,
        title="Discard recovery audio",
        text=(
            f"Discard {noun}? This permanently deletes the recovery audio. "
            "Any separate copies in your recordings folder are unchanged."
        ),
        buttons=QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        default_button=QtWidgets.QMessageBox.No,
        parent=parent,
    )
    return box.exec() == QtWidgets.QMessageBox.Yes


class _PathLabel(ElidingLabel):
    """One line that keeps both ends of a long path; the tooltip has it all."""

    elide_mode = QtCore.Qt.ElideMiddle


class UnfinishedRecordingsDialog(QtWidgets.QDialog):
    """One fixed-size window for the whole decision.

    The table shows a fixed number of rows and scrolls past them, the note
    never changes after the window opens, and the status line has its height
    reserved, so nothing moves while rows are transcribed or deleted.
    """

    _row_started = QtCore.Signal(str)
    _row_progress = QtCore.Signal(str, str)
    # Recording path, ok, transcript or error, language that ran, language not
    # offered (both "" when the recorded language was used), confirmed History link.
    _row_finished = QtCore.Signal(str, bool, str, str, str, str)
    _run_finished = QtCore.Signal()

    def __init__(
        self,
        *,
        recordings: Sequence[UnfinishedRecording],
        store: UnfinishedRecordingStore,
        transcribe: TranscribeRecording,
        keep_dir: Path,
        language_note: LanguageNote | None = None,
        guard_recovery_audio: Callable[..., AbstractContextManager[None]] | None = None,
        reveal: Callable[[Sequence[Path]], bool] = reveal_paths_in_file_manager,
        confirm_delete: Callable[[QtWidgets.QWidget, int], bool] = _confirm_delete,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._recordings = list(recordings)
        self._store = store
        self._transcribe = transcribe
        self._language_note = language_note or (lambda _recording: None)
        self._guard_recovery_audio = guard_recovery_audio or (
            lambda _path, **_kwargs: nullcontext()
        )
        self._keep_dir = Path(keep_dir)
        self._reveal = reveal
        self._confirm_delete = confirm_delete
        self._states = {str(item.path): _PENDING for item in self._recordings}
        self._unsaved_transcripts: dict[str, str] = {}
        self._running = False
        self.failed_transcriptions = 0

        self.setWindowTitle("Unfinished recordings")
        self.setWindowIcon(load_app_icon())
        apply_dialog_style(self)

        count = len(self._recordings)
        intro = QtWidgets.QLabel(
            f"{count} recording{'s' if count != 1 else ''} from an earlier session "
            "may still need transcription."
        )
        intro_font = intro.font()
        intro_font.setBold(True)
        intro.setFont(intro_font)

        self.table = QtWidgets.QTableWidget(count, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(QtCore.Qt.ElideRight)
        self._columns = TableColumns(
            self.table, layout="unfinished_columns", fill=len(_COLUMNS) - 1
        )
        for row, recording in enumerate(self._recordings):
            recorded = (
                recording.recorded_at.strftime("%Y-%m-%d %H:%M:%S")
                if recording.recorded_at is not None
                else "unknown"
            )
            cells = (
                recorded,
                format_duration(recording.duration_s),
                format_size(recording.size_bytes),
                "Not transcribed",
            )
            for column, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                item.setToolTip(str(recording.path) if column == 0 else text)
                self.table.setItem(row, column, item)
        self.table.itemSelectionChanged.connect(self._update_buttons)

        note = QtWidgets.QLabel(
            "An interruption, a transcription error or very quiet audio can leave "
            "a recording here. Use Show in folder to listen first.\n"
            "Transcribe saves the text in History. To paste it, use the re-paste "
            f'hotkey or choose "{TRAY_REPASTE_ACTION_LABEL}" in the tray.\n'
            "Keep without asking again moves all remaining files to the folder below. "
            "Ask again next start leaves them here."
        )
        note.setWordWrap(True)
        note.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
        make_label_selectable(note)

        # The destination of "Keep without asking again", shown before the click.
        self.keep_folder_label = _PathLabel(f"Recordings folder: {self._keep_dir}")
        make_label_selectable(self.keep_folder_label)

        self.status_label = ElidingLabel(
            "Discard removes the recovery file after confirmation."
            if count == 1
            else "Select rows to transcribe or discard individual recordings."
        )
        make_label_selectable(self.status_label)

        self.transcribe_selected_button = QtWidgets.QPushButton(
            "Transcribe selected", self
        )
        self.transcribe_selected_button.setVisible(count != 1)
        self.transcribe_all_button = QtWidgets.QPushButton(
            "Transcribe" if count == 1 else "Transcribe all", self
        )
        self.transcribe_all_button.setProperty("primary", True)
        self.reveal_button = QtWidgets.QPushButton("Show in folder", self)
        self.copy_transcript_button = QtWidgets.QPushButton("Copy transcript", self)
        self.delete_button = QtWidgets.QPushButton(
            "Discard recording..." if count == 1 else "Discard selected...", self
        )
        self.delete_button.setAutoDefault(False)
        self.keep_button = QtWidgets.QPushButton("Keep without asking again", self)
        self.later_button = QtWidgets.QPushButton(_LATER_TEXT, self)
        # "Close" once nothing is left to ask about; the width stays that of
        # the wider label.
        reserve_button_width_for_texts(self.later_button, (_LATER_TEXT, _CLOSE_TEXT))
        self.transcribe_selected_button.clicked.connect(self._transcribe_selected)
        self.transcribe_all_button.clicked.connect(self._transcribe_all)
        self.reveal_button.clicked.connect(self._reveal_rows)
        self.copy_transcript_button.clicked.connect(self._copy_selected_transcripts)
        self.delete_button.clicked.connect(self._delete_selected)
        self.keep_button.clicked.connect(self._keep_and_close)
        self.later_button.clicked.connect(self.reject)
        # The folders are reachable from the buttons that decide where the
        # audio stays; a wrapped path in the text above only got in the way.
        self.keep_button.setToolTip(f"Moves the audio to {self._keep_dir}")
        self.later_button.setToolTip(f"The audio stays in {self._store.directory}")

        row_actions = QtWidgets.QHBoxLayout()
        row_actions.addWidget(self.transcribe_all_button)
        row_actions.addWidget(self.transcribe_selected_button)
        row_actions.addWidget(self.reveal_button)
        row_actions.addStretch(1)
        row_actions.addWidget(self.delete_button)
        closing = QtWidgets.QHBoxLayout()
        closing.addWidget(self.copy_transcript_button)
        closing.addStretch(1)
        closing.addWidget(self.keep_button)
        closing.addWidget(self.later_button)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.table)
        layout.addLayout(row_actions)
        layout.addWidget(note)
        layout.addWidget(self.keep_folder_label)
        layout.addWidget(self.status_label)
        layout.addLayout(closing)

        self._row_started.connect(self._on_row_started)
        self._row_progress.connect(self._on_row_progress)
        self._row_finished.connect(self._on_row_finished)
        self._run_finished.connect(self._on_run_finished)

        self._fix_size(layout, note)
        self._update_buttons()

    def _fix_size(self, layout: QtWidgets.QVBoxLayout, note: QtWidgets.QLabel) -> None:
        self.ensurePolished()
        margins = layout.contentsMargins()
        width = max(_DIALOG_WIDTH, layout.minimumSize().width())
        text_width = width - margins.left() - margins.right()
        note.setFixedHeight(note.heightForWidth(text_width))
        # Under Windows, ResizeToContents can elide the timestamp and the
        # unit of a file size. Measure the final table font and reserve the
        # delegate's item padding before giving Status the remaining space.
        metrics = self.table.fontMetrics()
        padding = table_cell_padding(self.table)
        for column in range(len(_COLUMNS) - 1):
            value_width = max(
                (
                    metrics.horizontalAdvance(self.table.item(row, column).text())
                    for row in range(self.table.rowCount())
                ),
                default=0,
            )
            self._columns.defaults[column] = value_width + padding
        self._columns.fit()
        row_height = self.table.verticalHeader().defaultSectionSize()
        frame = self.table.frameWidth() * 2
        self.table.setFixedHeight(
            self.table.horizontalHeader().sizeHint().height()
            + row_height * min(self.table.rowCount(), _VISIBLE_ROWS)
            + frame
        )
        layout.activate()
        self.setMinimumWidth(width)
        self.setFixedHeight(layout.sizeHint().height())
        self.resize(width, self.height())
        self._rows_height = self.table.height()
        self._dialog_height = self.height()
        self.table.horizontalScrollBar().rangeChanged.connect(self._fit_scrollbar)
        self._fit_scrollbar()

    def _fit_scrollbar(self) -> None:
        bar = self.table.horizontalScrollBar()
        extra = bar.sizeHint().height() if bar.maximum() > 0 else 0
        self.table.setFixedHeight(self._rows_height + extra)
        self.setFixedHeight(self._dialog_height + extra)

    # -- rows ---------------------------------------------------------------

    def _row_of(self, recording_path: str) -> int:
        for row, recording in enumerate(self._recordings):
            if str(recording.path) == recording_path:
                return row
        return -1

    def _set_status_cell(
        self, recording_path: str, text: str, *, tooltip: str | None = None
    ) -> None:
        row = self._row_of(recording_path)
        if row < 0:
            return
        item = self.table.item(row, len(_COLUMNS) - 1)
        item.setText(text)
        item.setToolTip(text if tooltip is None else tooltip)

    def _selected(self) -> list[UnfinishedRecording]:
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        return [self._recordings[row] for row in rows]

    def _selected_unsaved_transcripts(self) -> list[str]:
        transcripts = self._unsaved_transcripts
        return [
            transcripts[str(item.path)]
            for item in (
                self._recordings if len(self._recordings) == 1 else self._selected()
            )
            if str(item.path) in transcripts
        ]

    def _actionable(
        self, recordings: Sequence[UnfinishedRecording]
    ) -> list[UnfinishedRecording]:
        return [
            item for item in recordings if self._states[str(item.path)] in _ACTIONABLE
        ]

    def _discard_candidates(self) -> list[UnfinishedRecording]:
        items = self._recordings if len(self._recordings) == 1 else self._selected()
        return self._actionable(items)

    def _update_buttons(self) -> None:
        remaining = self._actionable(self._recordings)
        selected = self._actionable(self._selected())
        idle = not self._running
        self.transcribe_all_button.setEnabled(idle and bool(remaining))
        self.transcribe_selected_button.setEnabled(idle and bool(selected))
        self.delete_button.setEnabled(idle and bool(self._discard_candidates()))
        self.keep_button.setEnabled(idle and bool(remaining))
        unresolved = any(state not in _RESOLVED for state in self._states.values())
        self.later_button.setText(_LATER_TEXT if unresolved else _CLOSE_TEXT)
        self.reveal_button.setEnabled(
            any(item.path.is_file() for item in self._selected() or self._recordings)
        )
        self.copy_transcript_button.setVisible(bool(self._unsaved_transcripts))
        self.copy_transcript_button.setEnabled(
            bool(self._selected_unsaved_transcripts())
        )

    def show_problem(self, text: str) -> None:
        """A problem found while gathering the recordings, shown as an error."""
        self._set_status(text, error=True)

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self.status_label.setStyleSheet("color: #b71c1c;" if error else "")

    # -- actions --------------------------------------------------------------

    def _transcribe_all(self) -> None:
        self._start_run(self._actionable(self._recordings))

    def _transcribe_selected(self) -> None:
        self._start_run(self._actionable(self._selected()))

    def _copy_selected_transcripts(self) -> None:
        transcripts = self._selected_unsaved_transcripts()
        if not transcripts:
            return
        if copy_text("\n\n".join(transcripts)):
            self._set_status("Selected transcript text copied.")
        else:
            self._set_status("Could not copy the selected text. Try again.", error=True)

    @property
    def has_unsaved_transcripts(self) -> bool:
        """Whether the notice still has text that did not reach History."""
        return bool(self._unsaved_transcripts)

    @property
    def pending_transcriptions(self) -> int:
        """Count the active batch's queued rows as well as its running row."""
        if not self._running:
            return 0
        return sum(state in (_QUEUED, _RUNNING) for state in self._states.values())

    def _start_run(self, recordings: list[UnfinishedRecording]) -> None:
        if self._running or not recordings:
            return
        self._running = True
        for item in recordings:
            self._states[str(item.path)] = _QUEUED
            self._set_status_cell(str(item.path), "Waiting")
        self._set_status(f"Transcribing {len(recordings)} recording(s)...")
        self._update_buttons()
        transcribe = self._transcribe
        language_note = self._language_note
        guard_recovery_audio = self._guard_recovery_audio

        def _run() -> None:
            # A window closed meanwhile only stops the reports: every
            # transcript still goes to history.
            emit = _emit_background_signal
            try:
                for item in recordings:
                    emit(self, "_row_started", str(item.path))

                    def _progress(message: str, recording_path=str(item.path)) -> None:
                        emit(self, "_row_progress", recording_path, str(message))

                    # Asked right before the transcription that decides it.
                    ran, not_offered = _language_fallback(language_note, item)
                    try:
                        ok, text = transcribe(item, _progress)
                    except Exception as exc:
                        ok, text = False, exception_reason(exc)
                    resolved_status = ""
                    if not ok:
                        try:
                            with guard_recovery_audio(
                                item.path,
                                recording_id=""
                                if item.id_conflict
                                else item.recording_id,
                            ):
                                pass
                        except RecoveryAudioLinkedError:
                            resolved_status = "Audio linked in History"
                        except RecoveryAlreadyTranscribedError:
                            resolved_status = "Already transcribed, in History"
                        except OSError:
                            pass
                    emit(
                        self,
                        "_row_finished",
                        str(item.path),
                        bool(ok),
                        str(text),
                        str(ran),
                        str(not_offered),
                        resolved_status,
                    )
            finally:
                emit(self, "_run_finished")

        try:
            threading.Thread(
                target=_run, name="stt_app_unfinished_recordings", daemon=True
            ).start()
        except _THREAD_START_ERRORS as exc:
            self.failed_transcriptions += len(recordings)
            for item in recordings:
                self._states[str(item.path)] = _PENDING
                self._set_status_cell(str(item.path), "Not transcribed")
            self._running = False
            self._set_status(
                f"The transcription could not start: {exception_reason(exc)}",
                error=True,
            )
            self._update_buttons()

    def _on_row_started(self, recording_path: str) -> None:
        self._states[recording_path] = _RUNNING
        self._set_status_cell(recording_path, "Transcribing...")

    def _on_row_progress(self, recording_path: str, message: str) -> None:
        if self._states.get(recording_path) == _RUNNING and message.strip():
            self._set_status_cell(recording_path, message.strip())

    def _on_row_finished(
        self,
        recording_path: str,
        ok: bool,
        text: str,
        ran: str,
        not_offered: str,
        resolved_status: str,
    ) -> None:
        if ok:
            self._unsaved_transcripts.pop(recording_path, None)
        else:
            text, unsaved = split_unsaved_transcript(text)
            if unsaved:
                self._unsaved_transcripts[recording_path] = unsaved
        if resolved_status:
            self._mark_linked(recording_path, text, status=resolved_status)
        elif ok:
            self._states[recording_path] = _DONE
            if ran:
                # One line: the cell elides on the right, so what says why the
                # language is another comes last and the whole text is the
                # tooltip, with where the audio stays.
                status = f"{ran} in History ({not_offered} unavailable for this model)"
                self._set_status_cell(
                    recording_path,
                    status,
                    tooltip=(
                        f"{status}. The recording is kept: Retranscribe... in "
                        "History runs it in another language."
                    ),
                )
            else:
                self._set_status_cell(recording_path, "Transcribed, in History")
        else:
            self.failed_transcriptions += 1
            self._states[recording_path] = _FAILED
            self._set_status_cell(recording_path, f"Failed: {text}")
        if recording_path in self._unsaved_transcripts:
            self._set_status_cell(
                recording_path,
                "Transcript not saved. Select this row and choose Copy transcript.",
                tooltip=text,
            )
        self._update_buttons()

    def _on_run_finished(self) -> None:
        self._running = False
        for recording_path, state in self._states.items():
            if state in (_QUEUED, _RUNNING):
                self.failed_transcriptions += 1
                self._states[recording_path] = _FAILED
                self._set_status_cell(
                    recording_path, "Transcription stopped before finishing"
                )
        failed = sum(1 for state in self._states.values() if state == _FAILED)
        done = sum(1 for state in self._states.values() if state == _DONE)
        if failed:
            self._set_status(
                f"{done} transcribed into History, {failed} failed; a failed "
                "recording stays here. Point at its status for the error.",
                error=True,
            )
        elif done:
            self._set_status(
                f"{done} transcribed into History and listed on the overlay as "
                "from an earlier session."
            )
        else:
            self._set_status("These recordings are already in History.")
        self._update_buttons()

    def _mark_linked(
        self,
        recording_path: str,
        detail: str,
        *,
        status: str = "Audio linked in History",
    ) -> None:
        self._states[recording_path] = _LINKED
        self._set_status_cell(recording_path, status, tooltip=detail)

    def _reveal_rows(self) -> None:
        chosen = self._selected() or self._recordings
        paths = [item.path for item in chosen if item.path.is_file()]
        if not paths:
            self._set_status("These recordings are no longer on disk.", error=True)
            return
        if not self._reveal(paths):
            self._set_status(
                f"Explorer could not be opened for {paths[0]}.", error=True
            )

    def _delete_selected(self) -> None:
        if self._running:
            return
        chosen = self._discard_candidates()
        if not chosen or not self._confirm_delete(self, len(chosen)):
            return
        errors = []
        for item in chosen:
            try:
                with self._guard_recovery_audio(item.path):
                    self._store.discard(item)
            except OSError as exc:
                if isinstance(exc, RecoveryAudioLinkedError):
                    self._mark_linked(str(item.path), str(exc))
                errors.append(f"{item.path.name}: {exc}")
                continue
            self._states[str(item.path)] = _DELETED
            self._set_status_cell(str(item.path), "Deleted")
        if errors:
            self._set_status("Not deleted: " + "; ".join(errors), error=True)
        else:
            self._set_status(f"{len(chosen)} recording(s) deleted.")
        self._update_buttons()

    def _keep_and_close(self) -> None:
        errors = []
        for item in self._actionable(self._recordings):
            try:
                with self._guard_recovery_audio(item.path):
                    self._store.move_to(item, self._keep_dir)
            except OSError as exc:
                if isinstance(exc, RecoveryAudioLinkedError):
                    self._mark_linked(str(item.path), str(exc))
                errors.append(f"{item.path.name}: {exc}")
                continue
            self._states[str(item.path)] = _MOVED
            self._set_status_cell(str(item.path), f"Moved to {self._keep_dir}")
        if errors:
            self._set_status("Not moved: " + "; ".join(errors), error=True)
            self._update_buttons()
            return
        self.accept()
