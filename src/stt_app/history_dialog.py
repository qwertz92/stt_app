from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .app_icon import load_app_icon
from .app_paths import resolve_recordings_dir
from .clipboard_copy import copy_text
from .config import DEFAULT_HISTORY_MAX_ITEMS, HISTORY_MAX_ITEMS_MAX
from .gui_thread import GuiThreadReporter
from .history_audio import (
    open_directory,
    resolve_history_audio,
    resolve_history_audio_path,
    reveal_path_in_file_manager,
)
from .history_ui_actions import (
    HISTORY_EMPTY_TEXT,
    HISTORY_LIMIT_LABEL,
    HISTORY_NO_MATCH_TEXT,
    HistoryDetailPane,
    add_history_search,
    confirm_history_limit_reduction,
    format_history_count_label,
    history_engine_label,
    history_entry_key,
    history_entry_tooltip,
    history_import_dialog_dir,
    history_limit_is_reduced,
    history_model_column_label,
    notify_history_edit,
    prompt_import_overflow,
    require_confirmed_history_reduction,
    run_history_clear,
    run_history_export,
    run_history_import,
    visible_history_entries,
)
from .persistence import lock_for_path
from .retranscribe_dialog import RetranscribeDialog
from .settings_dialog_helpers import exception_reason
from .settings_store import AppSettings, SettingsStore
from .transcript_edit_dialog import TranscriptEditDialog
from .transcript_history import (
    HistoryStorageSignature,
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
    failure_reason,
    format_history_timestamp,
    join_recent_entries_for_clipboard,
    map_recent_entry_rows,
    recent_entries_change_plan,
)
from .ui_feedback import (
    BUTTON_FEEDBACK_STYLESHEET,
    EmptyListNotice,
    reserve_button_width_for_texts,
    restore_vertical_scrollbar,
    set_button_feedback_state,
)

_LOGGER = logging.getLogger(__name__)

_COMPACT_TABLE_ROW_EXTRA_PX = 4
_TABLE_TEXT_PREVIEW_CHARS = 180


class HistoryDialog(QtWidgets.QDialog):
    def __init__(
        self,
        history_store: TranscriptHistoryStore,
        settings_store: SettingsStore,
        on_history_limit_changed: Callable[[int], None] | None = None,
        parent: QtWidgets.QWidget | None = None,
        autoload: bool = True,
        last_recording_store: object | None = None,
        controller: object | None = None,
        run_end_receiver: object | None = None,
    ) -> None:
        super().__init__(parent)
        self._history_store = history_store
        self._settings_store = settings_store
        self._on_history_limit_changed = on_history_limit_changed
        # Optional: without them the audio-linked actions stay disabled, which
        # keeps this dialog constructible from tests and non-app callers.
        self._last_recording_store = last_recording_store
        self._controller = controller
        # Whose `refresh_after_retranscription` runs when a retranscription
        # started here ends; this dialog by default. The presenter in `main`
        # passes itself, so whichever History is open by then shows the new
        # entry: a run can outlive this dialog and a reopened one.
        self._run_end_receiver = run_end_receiver
        self._entries: list[TranscriptHistoryEntry] = []
        self._history_snapshot: list[TranscriptHistoryEntry] = []
        self._history_reload_signature: tuple[HistoryStorageSignature, int] | None = (
            None
        )
        self._last_total_entries = 0
        self._copy_feedback_timer = QtCore.QTimer(self)
        self._copy_feedback_timer.setSingleShot(True)
        self._copy_feedback_timer.setInterval(1000)
        self._copy_feedback_timer.timeout.connect(self._reset_copy_feedback)

        settings = self._settings_store.load()
        self._history_limit = _normalize_history_limit(settings.history_max_items)
        self._display_timezone = str(
            getattr(settings, "display_timezone", "local") or "local"
        )

        self.setWindowTitle("Recent Transcriptions")
        self.setWindowIcon(load_app_icon())
        self.resize(1040, 660)
        self.setMinimumSize(700, 460)
        self.setModal(False)
        self.setWindowFlag(QtCore.Qt.Window, True)
        self.setWindowFlag(QtCore.Qt.WindowSystemMenuHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMinimizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMaximizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowCloseButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowContextHelpButtonHint, False)

        self.setStyleSheet(self._scrollbar_stylesheet())

        self._max_items_spin = QtWidgets.QSpinBox()
        self._max_items_spin.setRange(0, HISTORY_MAX_ITEMS_MAX)
        self._max_items_spin.setSpecialValueText("Unlimited (0)")
        self._max_items_spin.setKeyboardTracking(False)
        self._max_items_spin.setToolTip(
            "Maximum number of entries kept in transcript history (0 = unlimited)."
        )
        self._max_items_spin.setValue(self._history_limit)
        self._max_items_spin.valueChanged.connect(self._on_limit_spin_changed)

        self._history_count_label = QtWidgets.QLabel("")
        self._history_count_label.setStyleSheet("color: #555;")

        self._open_recordings_button = QtWidgets.QPushButton("Recordings folder")
        self._open_recordings_button.setToolTip(
            "Open the folder that holds the retained audio recordings."
        )
        self._open_recordings_button.clicked.connect(self._open_recordings_folder)

        controls = QtWidgets.QHBoxLayout()
        controls.setSpacing(6)
        controls.addWidget(QtWidgets.QLabel(HISTORY_LIMIT_LABEL))
        controls.addWidget(self._max_items_spin)
        controls.addWidget(self._open_recordings_button)
        controls.addStretch(1)
        controls.addWidget(self._history_count_label)

        self._table = QtWidgets.QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Time", "Engine", "Model", "Text"])
        self._table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self._table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        compact_row_height = max(
            self.fontMetrics().height() + _COMPACT_TABLE_ROW_EXTRA_PX,
            18,
        )
        self._table.verticalHeader().setMinimumSectionSize(compact_row_height)
        self._table.verticalHeader().setDefaultSectionSize(compact_row_height)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.ResizeToContents
        )
        self._table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.ResizeToContents
        )
        self._table.horizontalHeader().setSectionResizeMode(
            2, QtWidgets.QHeaderView.ResizeToContents
        )
        self._empty_notice = EmptyListNotice(self._table, HISTORY_EMPTY_TEXT)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        self._table.itemDoubleClicked.connect(self._on_item_double_clicked)
        self._table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_row_context_menu)
        # Ctrl+C on the table must copy every selected transcript, the same as
        # "Copy selected". Without an explicit shortcut the view's own handling
        # yields just the current cell, so a three-row selection silently
        # produced one entry in the clipboard.
        self._copy_shortcut = QtGui.QShortcut(
            QtGui.QKeySequence.Copy,
            self._table,
            activated=self._copy_selected,
        )
        self._copy_shortcut.setContext(QtCore.Qt.WidgetWithChildrenShortcut)

        self._detail = HistoryDetailPane()
        self._detail.setReadOnly(True)
        self._detail.setFont(self._table.font())
        self._detail.setMinimumHeight(self.fontMetrics().height() * 4)
        self._detail.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )

        self._splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.addWidget(self._table)
        self._splitter.addWidget(self._detail)
        self._splitter.setStretchFactor(0, 2)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([460, 220])

        self._refresh_button = QtWidgets.QPushButton("Refresh")
        self._refresh_button.clicked.connect(self.reload)

        self._export_button = QtWidgets.QPushButton("Export...")
        self._export_button.clicked.connect(self._export_history)

        self._import_button = QtWidgets.QPushButton("Import...")
        self._import_button.clicked.connect(self._import_history)

        self._clear_button = QtWidgets.QPushButton("Clear history")
        self._clear_button.clicked.connect(self._clear_history)

        self._copy_button = QtWidgets.QPushButton("Copy selected")
        self._copy_button.setEnabled(False)
        self._copy_button.clicked.connect(self._copy_selected)

        self._edit_button = QtWidgets.QPushButton("Edit selected")
        self._edit_button.setEnabled(False)
        self._edit_button.clicked.connect(self._edit_selected)

        self._retranscribe_button = QtWidgets.QPushButton("Retranscribe...")
        self._retranscribe_button.setToolTip(
            "Transcribe this entry's retained audio again, e.g. after "
            "dictating with the wrong language selected."
        )
        self._retranscribe_button.setEnabled(False)
        self._retranscribe_button.clicked.connect(self._retranscribe_selected)

        self._show_audio_button = QtWidgets.QPushButton("Show audio file")
        self._show_audio_button.setToolTip(
            "Open the file manager with this entry's retained audio selected."
        )
        self._show_audio_button.setEnabled(False)
        self._show_audio_button.clicked.connect(self._show_selected_audio_file)

        self._delete_button = QtWidgets.QPushButton("Delete selected")
        self._delete_button.setEnabled(False)
        self._delete_button.clicked.connect(self._delete_selected)

        self._close_button = QtWidgets.QPushButton("Close")
        self._close_button.clicked.connect(self.close)

        buttons = QtWidgets.QHBoxLayout()
        buttons.setSpacing(6)
        buttons.addWidget(self._refresh_button)
        buttons.addWidget(self._export_button)
        buttons.addWidget(self._import_button)
        buttons.addWidget(self._clear_button)
        buttons.addStretch(1)
        buttons.addWidget(self._copy_button)
        buttons.addWidget(self._edit_button)
        buttons.addWidget(self._retranscribe_button)
        buttons.addWidget(self._show_audio_button)
        buttons.addWidget(self._delete_button)
        buttons.addWidget(self._close_button)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        root.addLayout(controls)
        self._search_edit = add_history_search(root)
        self._search_edit.textChanged.connect(
            lambda _text: self._render_history_entries(query_changed=True)
        )
        root.addWidget(self._splitter, 1)
        root.addLayout(buttons)
        reserve_button_width_for_texts(
            self._copy_button,
            ("Copy selected", "Copied"),
        )

        if autoload:
            self.reload()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.ActivationChange and self.isActiveWindow():
            self.reload(force=True)

    def reload(self, force: bool = False) -> None:
        signature = self._current_history_reload_signature()
        if (
            not force
            and signature is not None
            and signature == self._history_reload_signature
        ):
            return
        self._history_snapshot, self._last_total_entries = (
            self._history_store.recent_entries_with_count(limit=0)
        )
        self._render_history_entries()
        self._history_reload_signature = signature

    def _render_history_entries(self, *, query_changed: bool = False) -> None:
        previous_selected_rows = self._selected_rows()
        previous_selected_entries = self._selected_entries()
        previous_scroll_value = self._table.verticalScrollBar().value()
        previous_entries = list(self._entries)
        query = self._search_edit.text()
        entries = visible_history_entries(
            self._history_snapshot, self._history_limit, query
        )
        if self._apply_reconciled_reload(
            previous_entries=previous_entries,
            entries=entries,
            allow_text_updates=not (query_changed or query.strip()),
            previous_selected_rows=previous_selected_rows,
            previous_scroll_value=previous_scroll_value,
        ):
            return

        self._entries = entries
        restored_selected_rows: list[int] = []
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.clearContents()
            self._table.setRowCount(len(self._entries))
            for row, entry in enumerate(self._entries):
                self._populate_row(row, entry)
                if any(entry == selected for selected in previous_selected_entries):
                    restored_selected_rows.append(row)
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)

        self._finish_reload(
            restored_selected_rows=restored_selected_rows,
            previous_selected_rows=previous_selected_rows,
            previous_scroll_value=previous_scroll_value,
        )

    def _current_history_reload_signature(
        self,
    ) -> tuple[HistoryStorageSignature, int] | None:
        getter = getattr(self._history_store, "storage_signature", None)
        if not callable(getter):
            return None
        return (getter(), self._history_limit)

    def _populate_row(self, row: int, entry: TranscriptHistoryEntry) -> None:
        self._table.setItem(
            row,
            0,
            QtWidgets.QTableWidgetItem(
                format_history_timestamp(entry.created_at, self._display_timezone)
            ),
        )
        tooltip = history_entry_tooltip(entry)
        engine_item = QtWidgets.QTableWidgetItem(history_engine_label(entry.engine))
        engine_item.setToolTip(tooltip)
        self._table.setItem(row, 1, engine_item)
        model_item = QtWidgets.QTableWidgetItem(
            history_model_column_label(entry.engine, entry.model)
        )
        model_item.setToolTip(tooltip)
        self._table.setItem(row, 2, model_item)
        self._table.setItem(
            row,
            3,
            QtWidgets.QTableWidgetItem(_preview_text(entry.text)),
        )

    def _apply_reconciled_reload(
        self,
        *,
        previous_entries: list[TranscriptHistoryEntry],
        entries: list[TranscriptHistoryEntry],
        allow_text_updates: bool,
        previous_selected_rows: list[int],
        previous_scroll_value: int,
    ) -> bool:
        changes = recent_entries_change_plan(
            previous_entries, entries, allow_text_updates=allow_text_updates
        )
        if not changes:
            self._entries = entries
            self._finish_reload(
                restored_selected_rows=[
                    row
                    for row in map_recent_entry_rows(changes, previous_selected_rows)
                    if 0 <= row < len(entries)
                ],
                previous_selected_rows=previous_selected_rows,
                previous_scroll_value=previous_scroll_value,
            )
            return True
        if not previous_entries and entries:
            return False
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            for change in reversed(changes):
                if change.kind == "delete":
                    self._remove_rows(change.previous_start, change.previous_stop)
                elif change.kind == "insert":
                    self._insert_rows(
                        change.previous_start,
                        entries[change.current_start : change.current_stop],
                    )
                elif change.kind == "update":
                    # `update` is only produced for equally sized ranges
                    # (see `diff_history_entry_lists`), so a mismatch here
                    # would be a bug rather than a case to tolerate.
                    for row, entry in zip(
                        range(change.previous_start, change.previous_stop),
                        entries[change.current_start : change.current_stop],
                        strict=True,
                    ):
                        self._populate_row(row, entry)
                elif change.kind == "replace":
                    self._remove_rows(change.previous_start, change.previous_stop)
                    self._insert_rows(
                        change.previous_start,
                        entries[change.current_start : change.current_stop],
                    )
                else:
                    return False
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)

        self._entries = entries
        restored_selected_rows = [
            row
            for row in map_recent_entry_rows(changes, previous_selected_rows)
            if 0 <= row < len(entries)
        ]
        self._finish_reload(
            restored_selected_rows=restored_selected_rows,
            previous_selected_rows=previous_selected_rows,
            previous_scroll_value=previous_scroll_value,
        )
        return True

    def _remove_rows(self, start: int, stop: int) -> None:
        for row in range(stop - 1, start - 1, -1):
            if 0 <= row < self._table.rowCount():
                self._table.removeRow(row)

    def _insert_rows(
        self,
        start: int,
        entries: list[TranscriptHistoryEntry],
    ) -> None:
        for entry in reversed(entries):
            self._table.insertRow(start)
            self._populate_row(start, entry)

    def _finish_reload(
        self,
        *,
        restored_selected_rows: list[int],
        previous_selected_rows: list[int],
        previous_scroll_value: int,
    ) -> None:
        searching = bool(self._search_edit.text().strip())
        self._update_history_count_label()
        self._empty_notice.set_empty(
            not self._entries,
            text=(
                HISTORY_NO_MATCH_TEXT
                if searching and self._last_total_entries
                else HISTORY_EMPTY_TEXT
            ),
        )
        if self._entries:
            rows_to_select = restored_selected_rows
            if not rows_to_select and not searching:
                fallback_row = (
                    previous_selected_rows[0] if previous_selected_rows else 0
                )
                rows_to_select = [min(fallback_row, len(self._entries) - 1)]
            # Silent: `clearSelection` alone announced "nothing selected",
            # which cleared the detail pane (and its scroll position) before
            # the same rows were selected again. The pane is refreshed once,
            # below, and the pane keeps its place when it is the same entry.
            selection_model = self._table.selectionModel()
            blocker = QtCore.QSignalBlocker(selection_model)
            self._select_rows(rows_to_select)
            del blocker
            # The view repaints a selection from the signal held back above.
            self._table.viewport().update()
            restore_vertical_scrollbar(self._table, previous_scroll_value)
            self._on_selection_changed()
        else:
            self._detail.clear()
            self._copy_button.setEnabled(False)
            self._edit_button.setEnabled(False)
            self._set_audio_actions_enabled(False)
            self._delete_button.setEnabled(False)
            self._reset_copy_feedback()

    def _on_selection_changed(self) -> None:
        entries = self._selected_entries()
        if not entries:
            self._detail.clear()
            self._copy_button.setEnabled(False)
            self._edit_button.setEnabled(False)
            self._set_audio_actions_enabled(False)
            self._delete_button.setEnabled(False)
            self._reset_copy_feedback()
            return
        if len(entries) == 1:
            self._detail.show_text(
                history_entry_key(self._entries, self._selected_rows()[0]),
                entries[0].text,
            )
            self._copy_button.setEnabled(bool(entries[0].text))
            self._edit_button.setEnabled(bool(entries[0].text))
            self._set_audio_actions_enabled(
                self._entry_audio_path(entries[0]) is not None
            )
        else:
            self._detail.show_text("selection", f"{len(entries)} entries selected.")
            self._copy_button.setEnabled(any(bool(entry.text) for entry in entries))
            self._edit_button.setEnabled(False)
            # Both actions act on exactly one recording.
            self._set_audio_actions_enabled(False)
        self._delete_button.setEnabled(True)
        self._reset_copy_feedback()

    def _set_audio_actions_enabled(self, enabled: bool) -> None:
        self._show_audio_button.setEnabled(bool(enabled))
        # Retranscribing additionally needs the controller's worker lane.
        self._retranscribe_button.setEnabled(
            bool(enabled) and self._controller is not None
        )

    def _entry_audio_path(self, entry: TranscriptHistoryEntry):
        """The entry's retained audio file, when it still exists."""
        return resolve_history_audio_path(entry, self._last_recording_store)

    def _open_recordings_folder(self) -> None:
        directory = None
        try:
            # Re-read the setting: it can change while this dialog stays open.
            settings = self._settings_store.load()
            directory = resolve_recordings_dir(
                str(getattr(settings, "recordings_dir", "") or "")
            )
            if not directory.is_dir():
                QtWidgets.QMessageBox.information(
                    self,
                    "No recordings folder",
                    f"The recordings folder does not exist yet:\n{directory}",
                )
                return
            if open_directory(directory):
                return
            detail = "The file manager could not open this folder."
        except (OSError, ValueError) as exc:
            detail = exception_reason(exc)
            if isinstance(exc, OSError) and exc.filename:
                directory = directory or Path(exc.filename)
                detail = exc.strerror or detail
        location = f"\n{directory}" if directory is not None else ""
        QtWidgets.QMessageBox.warning(
            self,
            "Recordings folder",
            f"{detail}{location}\n\nCheck the folder in Settings > Audio.",
        )

    def _show_selected_audio_file(self) -> None:
        entries = self._selected_entries()
        if len(entries) != 1:
            return
        audio_path = self._entry_audio_path(entries[0])
        if audio_path is None:
            self._report_missing_audio()
            return
        reveal_path_in_file_manager(audio_path)

    def _retranscribe_selected(self) -> None:
        entries = self._selected_entries()
        if len(entries) != 1 or self._controller is None:
            return
        entry = entries[0]
        selection = resolve_history_audio(entry, self._last_recording_store)
        if selection is None:
            self._report_missing_audio()
            return
        dialog = RetranscribeDialog(
            entry=entry,
            audio_path=selection.path,
            base_settings=self._controller.settings,
            transcribe=functools.partial(
                _retranscribe_and_report,
                self._controller,
                GuiThreadReporter(self._run_end_receiver or self),
                expected_recording_id=selection.recording_id,
            ),
            on_unseen_failure=functools.partial(
                _report_unseen_retranscription_failure, self._controller
            ),
            parent=self,
        )
        dialog.exec()

    def refresh_after_retranscription(self) -> None:
        """Show a retranscription's new entry, whenever the run ends.

        The run outlives its dialog: closed mid-run, the dialog is gone when
        the controller saves the transcript, so the list refreshes from here
        rather than from the dialog.
        """
        self.reload(force=True)

    def _report_missing_audio(self) -> None:
        QtWidgets.QMessageBox.information(
            self,
            "Audio not available",
            "The audio for this history entry is no longer available.",
        )
        self._on_selection_changed()

    def _show_row_context_menu(self, position: QtCore.QPoint) -> None:
        index = self._table.indexAt(position)
        if index.isValid() and index.row() not in self._selected_rows():
            self._table.selectRow(index.row())
        entries = self._selected_entries()
        if not entries:
            return
        menu = QtWidgets.QMenu(self)
        copy_action = menu.addAction("Copy")
        copy_action.setEnabled(self._copy_button.isEnabled())
        edit_action = menu.addAction("Edit...")
        edit_action.setEnabled(self._edit_button.isEnabled())
        menu.addSeparator()
        retranscribe_action = menu.addAction("Retranscribe...")
        retranscribe_action.setEnabled(self._retranscribe_button.isEnabled())
        show_audio_action = menu.addAction("Show audio file")
        show_audio_action.setEnabled(self._show_audio_button.isEnabled())
        menu.addSeparator()
        delete_action = menu.addAction("Delete")
        delete_action.setEnabled(self._delete_button.isEnabled())

        chosen = menu.exec(self._table.viewport().mapToGlobal(position))
        if chosen is None:
            return
        if chosen is copy_action:
            self._copy_selected()
        elif chosen is edit_action:
            self._edit_selected()
        elif chosen is retranscribe_action:
            self._retranscribe_selected()
        elif chosen is show_audio_action:
            self._show_selected_audio_file()
        elif chosen is delete_action:
            self._delete_selected()

    def _selected_rows(self) -> list[int]:
        selected = self._table.selectionModel().selectedRows()
        rows = sorted({index.row() for index in selected})
        return [row for row in rows if 0 <= row < len(self._entries)]

    def _selected_entries(self) -> list[TranscriptHistoryEntry]:
        return [self._entries[row] for row in self._selected_rows()]

    def _selected_row(self) -> int | None:
        rows = self._selected_rows()
        if len(rows) != 1:
            return None
        return rows[0]

    def _select_rows(self, rows: list[int]) -> None:
        selection_model = self._table.selectionModel()
        if selection_model is None:
            return
        selection_model.clearSelection()
        model = self._table.model()
        for row in rows:
            if row < 0 or row >= self._table.rowCount():
                continue
            top_left = model.index(row, 0)
            bottom_right = model.index(row, self._table.columnCount() - 1)
            selection = QtCore.QItemSelection(top_left, bottom_right)
            selection_model.select(
                selection,
                QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows,
            )
        if rows:
            current_row = min(max(rows[0], 0), self._table.rowCount() - 1)
            selection_model.setCurrentIndex(
                model.index(current_row, 0),
                QtCore.QItemSelectionModel.NoUpdate,
            )

    def _copy_selected(self) -> None:
        text = join_recent_entries_for_clipboard(self._selected_entries())
        if not text or not copy_text(text):
            return
        self._flash_copy_feedback()

    def _on_item_double_clicked(self, item: QtWidgets.QTableWidgetItem) -> None:
        """Copy the double-clicked entry's transcript to the clipboard."""
        row = item.row()
        if not 0 <= row < len(self._entries):
            return
        text = self._entries[row].text
        if not text or not copy_text(text):
            return
        self._flash_copy_feedback()

    def _flash_copy_feedback(self) -> None:
        self._copy_button.setText("Copied")
        set_button_feedback_state(self._copy_button, "success")
        self._copy_feedback_timer.start()

    def _edit_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        entry = self._entries[row]
        next_text = TranscriptEditDialog.get_text(self, entry.text)
        if next_text is None or next_text == entry.text:
            return
        try:
            updated = self._history_store.update_entry_text(entry, next_text)
        except Exception as exc:
            # A store that could not read its file refuses to write it
            # (`persistence.StoreUnavailableError`). Unguarded that escaped
            # into the Qt slot, whose traceback goes to a stderr a windowed
            # build does not have, so the button did nothing at all. Reported
            # in the box this dialog already reports a failed save in, with
            # the refusal's own wording -- it names the file and says to try
            # again in a moment.
            QtWidgets.QMessageBox.warning(self, "Edit failed", str(exc))
            return
        if updated <= 0:
            QtWidgets.QMessageBox.information(
                self,
                "Entry not found",
                "The selected history entry could not be updated.",
            )
            return
        notify_history_edit(self._controller, entry, next_text)
        self.reload(force=True)
        if row < self._table.rowCount():
            self._table.selectRow(row)

    def _reset_copy_feedback(self) -> None:
        self._copy_button.setText("Copy selected")
        set_button_feedback_state(self._copy_button, None)

    @staticmethod
    def _scrollbar_stylesheet() -> str:
        return (
            BUTTON_FEEDBACK_STYLESHEET
            + """
        QScrollBar:vertical {
            width: 12px;
            background: transparent;
            margin: 0;
        }
        QScrollBar::handle:vertical {
            min-height: 36px;
            background: #c4cdd8;
            border-radius: 6px;
        }
        QScrollBar::handle:vertical:hover {
            background: #b0bac6;
        }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
            height: 0;
        }
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
            background: transparent;
        }
        QScrollBar:horizontal {
            height: 12px;
            background: transparent;
            margin: 0;
        }
        QScrollBar::handle:horizontal {
            min-width: 36px;
            background: #c4cdd8;
            border-radius: 6px;
        }
        QScrollBar::handle:horizontal:hover {
            background: #b0bac6;
        }
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
            width: 0;
        }
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
            background: transparent;
        }
        """
        )

    def _delete_selected(self) -> None:
        entries = self._selected_entries()
        if not entries:
            return
        count = len(entries)
        prompt = (
            "Delete the selected transcription from history?"
            if count == 1
            else f"Delete {count} selected transcriptions from history?"
        )
        answer = QtWidgets.QMessageBox.question(
            self,
            "Delete history entry" if count == 1 else "Delete history entries",
            prompt,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return
        try:
            removed = self._history_store.delete_entries(entries)
        except Exception as exc:
            # See `_edit_selected`: the confirmation was given, nothing was
            # deleted, and without this the list simply kept its rows.
            QtWidgets.QMessageBox.warning(self, "Delete failed", str(exc))
            return
        if removed <= 0:
            QtWidgets.QMessageBox.information(
                self,
                "Entry not found",
                "The selected history entries could not be removed.",
            )
            return
        self.reload(force=True)

    def _on_limit_spin_changed(self, value: int) -> None:
        next_limit = _normalize_history_limit(value)
        if next_limit == self._history_limit:
            return

        current_count = self._last_total_entries
        confirmed_count = None
        if next_limit > 0:
            try:
                committed_limit = self._load_settings_for_edit().history_max_items
                if history_limit_is_reduced(committed_limit, next_limit):
                    confirmed_count = confirm_history_limit_reduction(
                        self, self._history_store, next_limit
                    )
                    if confirmed_count is None:
                        self._set_max_items_spin_value(self._history_limit)
                        return
                    current_count = confirmed_count
            except OSError as exc:
                self._set_max_items_spin_value(self._history_limit)
                QtWidgets.QMessageBox.warning(self, "History limit unchanged", str(exc))
                return

        current_visible = _visible_history_count(current_count, self._history_limit)
        previous_limit = self._persist_limit(
            next_limit, confirmed_count=confirmed_count
        )
        if previous_limit is None:
            self._set_max_items_spin_value(self._history_limit)
            return

        if history_limit_is_reduced(previous_limit, next_limit):
            try:
                self._history_store.apply_max_items(next_limit)
            except Exception as exc:
                # The limit itself was persisted by `_persist_limit` above and
                # the trim behind it was not, so the spin box keeps the new
                # value -- the setting really is stored -- and the count label
                # keeps the number it showed, which is still the truth. Only
                # the deletion did not happen, which is what the box says.
                QtWidgets.QMessageBox.warning(self, "History not trimmed", str(exc))
                return
            current_count = min(current_count, next_limit)

        self._last_total_entries = current_count
        self._update_history_count_label(current_count)
        if _visible_history_count(current_count, next_limit) != current_visible:
            self.reload(force=True)

    def _load_settings_for_edit(self) -> AppSettings:
        load = getattr(self._settings_store, "load_for_edit", self._settings_store.load)
        return load()

    def _persist_limit(
        self, limit: int, *, confirmed_count: int | None = None
    ) -> int | None:
        """Save the limit and return the prior committed limit on success."""
        try:
            # Appends use the history lock before reading the committed limit.
            history_lock = (
                lock_for_path(self._history_store.path) if limit else nullcontext()
            )
            with history_lock, lock_for_path(self._settings_store.path):
                settings = self._load_settings_for_edit()
                previous_limit = settings.history_max_items
                require_confirmed_history_reduction(
                    self._history_store, previous_limit, limit, confirmed_count
                )
                self._settings_store.save(replace(settings, history_max_items=limit))
        except Exception as exc:
            QtWidgets.QMessageBox.warning(
                self,
                "Save failed",
                f"Failed to persist history setting: {exc}",
            )
            return None
        self._history_limit = limit
        if callable(self._on_history_limit_changed):
            self._on_history_limit_changed(limit)
        return previous_limit

    def _export_history(self) -> None:
        def _on_exported(count: int, path: str) -> None:
            QtWidgets.QMessageBox.information(
                self,
                "Export complete",
                f"Exported {count} entr{'y' if count == 1 else 'ies'} to:\n{path}",
            )

        run_history_export(self, self._history_store, on_exported=_on_exported)

    def _import_history(self) -> None:
        def _on_imported(message: str, active_limit: int) -> None:
            if active_limit != self._history_limit:
                self._history_limit = active_limit
                self._set_max_items_spin_value(active_limit)
            self.reload(force=True)
            QtWidgets.QMessageBox.information(self, "History import", message)

        run_history_import(
            self,
            self._history_store,
            dialog_dir=self._import_dialog_dir(),
            load_limit=lambda: _normalize_history_limit(
                self._load_settings_for_edit().history_max_items
            ),
            prompt_overflow=self._prompt_import_overflow,
            persist_limit=lambda limit: self._persist_limit(limit) is not None,
            set_limit_widget=self._set_max_items_spin_value,
            on_imported=_on_imported,
        )

    def _set_max_items_spin_value(self, value: int) -> None:
        blocker = QtCore.QSignalBlocker(self._max_items_spin)
        self._max_items_spin.setValue(value)
        del blocker

    def _import_dialog_dir(self) -> str:
        return history_import_dialog_dir(self._history_store)

    def _update_history_count_label(self, total: int | None = None) -> None:
        count = self._last_total_entries if total is None else int(total)
        matches = len(self._entries) if self._search_edit.text().strip() else None
        self._history_count_label.setText(
            format_history_count_label(count, self._history_limit, matches=matches)
        )

    def _prompt_import_overflow(
        self,
        *,
        import_count: int,
        free_slots: int,
        max_items: int,
    ) -> str:
        return prompt_import_overflow(
            self,
            import_count=import_count,
            free_slots=free_slots,
            max_items=max_items,
        )

    def _clear_history(self) -> None:
        run_history_clear(
            self,
            self._history_store,
            on_cleared=lambda: self.reload(force=True),
        )


def _retranscribe_and_report(
    controller,
    history_reporter: GuiThreadReporter,
    path,
    settings,
    progress_callback,
    *,
    expected_recording_id: str | None = None,
):
    """Run one retranscription on the worker thread, then refresh History.

    Module level and handed the controller and a reporter rather than the
    dialog, because it runs on the worker thread, which must hold no Qt
    widget (`gui_thread`). The controller saves the transcript to history
    before this returns, whatever became of either dialog.

    Both ends are logged, never the transcript: the owner's crash of
    2026-10-23 happened on this path, and the log showed nothing of it. A
    failure is a warning with its reason, since its dialog may be closed.
    """
    _LOGGER.info(
        "history_retranscription_started engine=%s language=%s audio=%s",
        settings.engine,
        settings.language_mode,
        Path(str(path)).name,
    )
    selection = (
        {"expected_recording_id": expected_recording_id}
        if expected_recording_id is not None
        else {}
    )
    try:
        ok, text = controller.transcribe_audio_file(
            path,
            settings_override=settings,
            progress_callback=progress_callback,
            **selection,
        )
    except Exception as exc:
        _LOGGER.warning(
            "history_retranscription_failed reason=%s",
            exception_reason(exc),
            exc_info=True,
        )
        raise
    else:
        if ok:
            _LOGGER.info("history_retranscription_finished chars=%d", len(text or ""))
        else:
            _LOGGER.warning(
                "history_retranscription_failed reason=%s",
                failure_reason(str(text or "")),
            )
        return ok, text
    finally:
        history_reporter.post("refresh_after_retranscription")


def _report_unseen_retranscription_failure(controller, message: str) -> None:
    """Tell the tray about a failed retranscription whose dialog was closed.

    Runs on the GUI thread, from the dialog's report of the failure that
    found the dialog gone (`RetranscribeDialog`); nothing else would show it.
    Through the tray notification of a failed queued transcription.
    """
    controller.background_transcription_failed.emit(
        f"Retranscription from History failed: {failure_reason(message)}"
    )


def _normalize_history_limit(value: int) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return DEFAULT_HISTORY_MAX_ITEMS
    if limit < 0:
        return 0
    return min(limit, HISTORY_MAX_ITEMS_MAX)


def _visible_history_count(total: int, limit: int) -> int:
    if limit == 0:
        return max(0, int(total))
    return min(max(0, int(total)), max(0, int(limit)))


def _preview_text(value: str) -> str:
    text = str(value or "").strip().replace("\n", " ")
    if len(text) <= _TABLE_TEXT_PREVIEW_CHARS:
        return text
    return f"{text[:_TABLE_TEXT_PREVIEW_CHARS]}..."
