"""Settings dialog: history mixin (split from settings_dialog.py)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .clipboard_copy import copy_text
from .config import (
    DEFAULT_DISPLAY_TIMEZONE,
    DEFAULT_HISTORY_MAX_ITEMS,
    HISTORY_MAX_ITEMS_MAX,
    VALID_DISPLAY_TIMEZONES,
)
from .dialog_style import make_label_selectable
from .history_audio import (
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
    format_history_count_label,
    history_engine_label,
    history_entry_key,
    history_entry_tooltip,
    history_import_dialog_dir,
    history_model_column_label,
    notify_history_edit,
    prompt_import_overflow,
    run_history_clear,
    run_history_export,
    run_history_import,
    visible_history_entries,
)
from .settings_dialog_helpers import (
    _HISTORY_TIMEZONE_LABELS,
    ElidingLabel,
    _WheelPassthroughComboBox,
    _WheelPassthroughSpinBox,
    mark_default_choice,
)
from .transcript_edit_dialog import TranscriptEditDialog
from .transcript_history import (
    HistoryStorageSignature,
    TranscriptHistoryEntry,
    format_history_timestamp,
    join_recent_entries_for_clipboard,
    map_recent_entry_rows,
    recent_entries_change_plan,
)
from .ui_feedback import (
    EmptyListNotice,
    restore_vertical_scrollbar,
    set_button_feedback_state,
)

# Space between the two labelled controls of the History tab's top row, so
# "History Limit" and "Time Zone" read as two settings rather than one.
_HISTORY_CONTROL_GROUP_GAP_PX = 12


class _HistoryTabMixin:
    def _build_history_tab(self) -> None:
        tab, content = self._create_scroll_tab()
        self._history_tab = tab
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self.history_max_spin = _WheelPassthroughSpinBox()
        self.history_max_spin.setRange(0, HISTORY_MAX_ITEMS_MAX)
        self.history_max_spin.setSpecialValueText("Unlimited (0)")
        self.history_max_spin.setKeyboardTracking(False)
        self.history_max_spin.setValue(DEFAULT_HISTORY_MAX_ITEMS)
        self.history_max_spin.setToolTip(
            "Maximum transcript history items stored (0 = unlimited)."
        )
        self.history_max_spin.valueChanged.connect(
            lambda _value: self._refresh_history_list()
        )
        # Elided, not a plain label: its text grows with the entry count and
        # the limit, and a plain label's full width is its minimum width, so
        # beside the two controls it pushed this row past the dialog's
        # minimum width (measured: 689 px against a 585 px viewport).
        self.history_count_label = ElidingLabel("")
        self.history_count_label.setStyleSheet("color: #555;")
        self.history_count_label.setAlignment(
            QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter
        )

        # Lives here rather than on a general tab: it changes nothing but how
        # this list (and the History window) prints its timestamps, so the
        # effect is visible in the same view as the control.
        self.history_timezone_combo = _WheelPassthroughComboBox()
        for value in VALID_DISPLAY_TIMEZONES:
            self.history_timezone_combo.addItem(
                _HISTORY_TIMEZONE_LABELS.get(value, value.upper()),
                value,
            )
        self.history_timezone_combo.setToolTip(
            "Transcript history is stored in UTC. This only changes how times "
            "are shown in Settings and the History window."
        )
        mark_default_choice(self.history_timezone_combo, DEFAULT_DISPLAY_TIMEZONE)
        # Connected after the items exist: the first addItem moves the index
        # from -1 to 0, and the list this refreshes is built further down.
        self.history_timezone_combo.currentIndexChanged.connect(
            lambda _index: self._refresh_history_list(force=True)
        )

        history_controls = QtWidgets.QHBoxLayout()
        self._configure_button_row(history_controls)
        history_controls.addWidget(QtWidgets.QLabel(HISTORY_LIMIT_LABEL))
        history_controls.addWidget(self.history_max_spin)
        history_controls.addSpacing(_HISTORY_CONTROL_GROUP_GAP_PX)
        history_controls.addWidget(QtWidgets.QLabel("Time Zone"))
        history_controls.addWidget(self.history_timezone_combo)
        # The count takes the leftover space itself (stretch 1) and is
        # right-aligned; beside an addStretch its Ignored width gets nothing.
        history_controls.addWidget(self.history_count_label, 1)
        layout.addLayout(history_controls)
        # The default is said where the limit is changed. A limit below the
        # stored count asks before Save deletes entries.
        history_limit_hint = QtWidgets.QLabel(
            "Entries beyond the limit are removed, oldest first; 0 keeps "
            f"everything. Default: {DEFAULT_HISTORY_MAX_ITEMS}."
        )
        history_limit_hint.setWordWrap(True)
        self.history_limit_hint_label = history_limit_hint
        self._style_note_label(history_limit_hint)
        layout.addWidget(history_limit_hint)

        history_box = QtWidgets.QGroupBox("Transcript History")
        history_box.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )
        history_layout = QtWidgets.QVBoxLayout(history_box)
        history_layout.setContentsMargins(10, 10, 10, 10)
        history_layout.setSpacing(6)
        self._history_snapshot: list[TranscriptHistoryEntry] = []
        self._history_snapshot_total = 0
        self.history_search_edit = add_history_search(history_layout)
        self.history_search_edit.textChanged.connect(
            lambda _text: self._render_history_entries(query_changed=True)
        )

        self.history_list = QtWidgets.QListWidget()
        history_font = QtGui.QFont(self.font())
        self.history_list.setFont(history_font)
        self.history_list.setSelectionMode(
            QtWidgets.QAbstractItemView.ExtendedSelection
        )
        self._configure_compact_list_widget(self.history_list, expand=True)
        # Ctrl+C must copy every selected transcript, matching "Copy selected"
        # and the standalone History dialog.
        self.history_copy_shortcut = QtGui.QShortcut(
            QtGui.QKeySequence.Copy,
            self.history_list,
            activated=self._copy_selected_history,
        )
        self.history_copy_shortcut.setContext(QtCore.Qt.WidgetWithChildrenShortcut)
        self._history_empty_notice = EmptyListNotice(
            self.history_list, HISTORY_EMPTY_TEXT
        )
        self.history_list.itemSelectionChanged.connect(self._on_history_item_selected)
        self.history_list.itemDoubleClicked.connect(
            self._on_history_item_double_clicked
        )

        self.history_detail = HistoryDetailPane()
        self.history_detail.setReadOnly(True)
        self.history_detail.setFont(history_font)
        self.history_detail.setMinimumHeight(self.fontMetrics().height() * 4)
        self.history_detail.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )

        self.history_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.history_splitter.setChildrenCollapsible(False)
        self.history_splitter.addWidget(self.history_list)
        self.history_splitter.addWidget(self.history_detail)
        self.history_splitter.setStretchFactor(0, 2)
        self.history_splitter.setStretchFactor(1, 1)
        self.history_splitter.setSizes([400, 200])
        history_layout.addWidget(self.history_splitter, 1)

        history_management_buttons = QtWidgets.QHBoxLayout()
        self._configure_button_row(history_management_buttons)
        self.history_refresh_button = QtWidgets.QPushButton("Refresh")
        self.history_refresh_button.clicked.connect(self._refresh_history_list)
        self.history_export_button = QtWidgets.QPushButton("Export...")
        self.history_export_button.clicked.connect(self._export_history)
        self.history_import_button = QtWidgets.QPushButton("Import...")
        self.history_import_button.clicked.connect(self._import_history)
        self.history_clear_button = QtWidgets.QPushButton("Clear history")
        self.history_clear_button.clicked.connect(self._clear_history)
        self.history_copy_button = QtWidgets.QPushButton("Copy selected")
        self.history_copy_button.clicked.connect(self._copy_selected_history)
        self.history_copy_button.setEnabled(False)
        self.history_edit_button = QtWidgets.QPushButton("Edit selected")
        self.history_edit_button.clicked.connect(self._edit_selected_history)
        self.history_edit_button.setEnabled(False)
        self.history_retranscribe_button = QtWidgets.QPushButton("Retranscribe...")
        self.history_retranscribe_button.setToolTip(
            "Open this entry's retained audio on Import Audio, where you can "
            "choose a different engine or model before transcribing it again."
        )
        self.history_retranscribe_button.clicked.connect(
            self._prepare_selected_history_retranscription
        )
        self.history_retranscribe_button.setEnabled(False)
        self.history_show_audio_button = QtWidgets.QPushButton("Show audio file")
        self.history_show_audio_button.setToolTip(
            "Open File Explorer and select the retained audio for this entry."
        )
        self.history_show_audio_button.clicked.connect(
            self._show_selected_history_audio_file
        )
        self.history_show_audio_button.setEnabled(False)
        self.history_delete_button = QtWidgets.QPushButton("Delete selected")
        self.history_delete_button.clicked.connect(self._delete_selected_history)
        self.history_delete_button.setEnabled(False)
        history_management_buttons.addWidget(self.history_refresh_button)
        history_management_buttons.addWidget(self.history_export_button)
        history_management_buttons.addWidget(self.history_import_button)
        history_management_buttons.addWidget(self.history_clear_button)
        history_management_buttons.addStretch(1)
        history_layout.addLayout(history_management_buttons)

        history_entry_buttons = QtWidgets.QHBoxLayout()
        self._configure_button_row(history_entry_buttons)
        history_entry_buttons.addWidget(self.history_copy_button)
        history_entry_buttons.addWidget(self.history_edit_button)
        history_entry_buttons.addWidget(self.history_retranscribe_button)
        history_entry_buttons.addWidget(self.history_show_audio_button)
        history_entry_buttons.addWidget(self.history_delete_button)
        history_entry_buttons.addStretch(1)
        history_layout.addLayout(history_entry_buttons)

        self.history_status_label = QtWidgets.QLabel("")
        make_label_selectable(self.history_status_label)
        self.history_status_label.setWordWrap(True)
        self.history_status_label.setStyleSheet("color: #555;")
        # Reserve the space instead of toggling visibility: the label sits
        # below the stretching history splitter, so appearing and disappearing
        # resized the visible transcript list after every export/import/delete.
        self._reserve_dynamic_hint_height(self.history_status_label)
        history_layout.addWidget(self.history_status_label)

        layout.addWidget(history_box, 1)
        self._history_tab_index = self.tabs.addTab(tab, "History")

    def _set_history_status(self, message: str, *, error: bool = False) -> None:
        text = str(message or "").strip()
        self.history_status_label.setText(text)
        self.history_status_label.setStyleSheet(
            "color: #b71c1c;" if error else "color: #555;"
        )
        self.history_status_label.setToolTip(text)

    def _update_history_count_label(self, total: int, matches: int | None) -> None:
        self.history_count_label.setText(
            format_history_count_label(
                total, self.history_max_spin.value(), matches=matches
            )
        )

    def _export_history(self) -> None:
        def _on_exported(count: int, path: str) -> None:
            self._set_history_status(
                f"Exported {count} entr{'y' if count == 1 else 'ies'} to {path}"
            )

        run_history_export(self, self._history_store, on_exported=_on_exported)

    def _import_history(self) -> None:
        run_history_import(
            self,
            self._history_store,
            dialog_dir=history_import_dialog_dir(self._history_store),
            load_limit=lambda: self._load_settings_for_edit().history_max_items,
            prompt_overflow=self._prompt_history_import_overflow,
            persist_limit=self._persist_history_limit_now,
            set_limit_widget=self._set_history_max_spin_value,
            on_imported=self._on_history_imported,
        )

    def _prompt_history_import_overflow(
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

    def _persist_history_limit_now(self, limit: int) -> bool:
        # Loaded fresh, exactly like `history_dialog._persist_limit`. This is
        # the third settings-writing path in this dialog and was the only one
        # that wrote from the dialog-open snapshot, so choosing "import all
        # and set unlimited" wrote back a stale overlay opacity, pin state and
        # language -- undoing, by importing history, whatever the user had
        # changed on the overlay while Settings was open.
        try:
            updated = replace(self._load_settings_for_edit(), history_max_items=limit)
            self._settings_store.save(updated)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(
                self,
                "Save failed",
                f"Failed to persist history setting: {exc}",
            )
            return False
        self._loaded_settings = updated
        # Tell the controller, exactly as `history_dialog._persist_limit` does
        # through its `on_history_limit_changed` callback. Without it the two
        # paths differed in more than "how the active limit is read": the
        # controller's own `_settings` kept the pre-import limit, and it is
        # that snapshot -- not the file -- that `add_entry` trims to. Measured:
        # 400 entries, "import all and set unlimited" with 500 more, disk limit
        # 0, controller limit still 500, and the next dictation destroyed 401
        # of them.
        #
        # It is deliberately after the write and not beside it: told first, the
        # controller would trim to a limit that never reached disk, and the
        # next reload would put the old one back -- transcripts deleted for a
        # setting the user never got.
        controller = getattr(self, "_controller", None)
        setter = getattr(controller, "set_history_max_items", None)
        if callable(setter):
            setter(limit)
        return True

    def _set_history_max_spin_value(self, value: int) -> None:
        blocker = QtCore.QSignalBlocker(self.history_max_spin)
        self.history_max_spin.setValue(value)
        del blocker
        # This and `_populate` are the only places a widget is written without
        # the user touching it, so both keep the edit baseline in step. Left
        # behind, choosing "import all and set unlimited" would look like a
        # deliberate limit edit to the next Save and re-write it over anything
        # another window had since chosen.
        self._populated_settings = replace(
            self._populated_settings, history_max_items=value
        )
        # And the unsaved-changes fingerprint, for the same reason.
        self._mark_widgets_clean((self.history_max_spin,))

    def _on_history_imported(self, message: str, _active_limit: int) -> None:
        self._set_history_status(message)
        self._refresh_history_list(force=True)

    def _clear_history(self) -> None:
        def _on_cleared() -> None:
            self._set_history_status("History cleared.")
            self._refresh_history_list(force=True)

        run_history_clear(self, self._history_store, on_cleared=_on_cleared)

    def _refresh_history_list(self, force: bool = False) -> None:
        signature = self._current_history_reload_signature()
        if (
            not force
            and signature is not None
            and signature == self._history_reload_signature
        ):
            return
        self._history_snapshot, self._history_snapshot_total = (
            self._history_store.recent_entries_with_count(0)
        )
        self._render_history_entries()
        self._history_reload_signature = signature

    def _render_history_entries(self, *, query_changed: bool = False) -> None:
        selected_rows = [
            row
            for row in (
                self.history_list.row(item)
                for item in self.history_list.selectedItems()
            )
            if row >= 0
        ]
        current_item = self.history_list.currentItem()
        current_row = (
            self.history_list.row(current_item) if current_item is not None else None
        )
        scroll_value = self.history_list.verticalScrollBar().value()
        query = self.history_search_edit.text()
        entries = visible_history_entries(
            self._history_snapshot, self.history_max_spin.value(), query
        )
        if self._apply_reconciled_history_refresh(
            entries=entries,
            allow_text_updates=not (query_changed or query.strip()),
            selected_rows=selected_rows,
            current_row=current_row,
            scroll_value=scroll_value,
        ):
            return

        self.history_list.setUpdatesEnabled(False)
        self.history_list.blockSignals(True)
        try:
            self.history_list.clear()
            for entry in entries:
                self.history_list.addItem(self._history_list_item(entry))
        finally:
            self.history_list.blockSignals(False)
            self.history_list.setUpdatesEnabled(True)

        self._history_entries = entries
        self._finish_history_refresh(
            entries=entries,
            selected_rows=selected_rows,
            current_row=current_row,
            scroll_value=scroll_value,
        )

    def _current_history_reload_signature(
        self,
    ) -> tuple[HistoryStorageSignature, int, str] | None:
        getter = getattr(self._history_store, "storage_signature", None)
        if not callable(getter):
            return None
        return (
            getter(),
            self.history_max_spin.value(),
            str(self.history_timezone_combo.currentData() or DEFAULT_DISPLAY_TIMEZONE),
        )

    def _history_list_item(
        self,
        entry: TranscriptHistoryEntry,
    ) -> QtWidgets.QListWidgetItem:
        text = entry.text.strip().replace("\n", " ")
        preview = text[:70] + ("..." if len(text) > 70 else "")
        display_timezone = str(
            self.history_timezone_combo.currentData() or DEFAULT_DISPLAY_TIMEZONE
        )
        timestamp = format_history_timestamp(entry.created_at, display_timezone)
        engine = history_engine_label(entry.engine)
        model = history_model_column_label(entry.engine, entry.model)
        label = f"{timestamp} | {engine}/{model} | {preview}"
        item = QtWidgets.QListWidgetItem(label)
        item.setToolTip(history_entry_tooltip(entry))
        item.setData(QtCore.Qt.UserRole, entry)
        self._apply_compact_list_item_size(self.history_list, item)
        return item

    def _apply_reconciled_history_refresh(
        self,
        *,
        entries: list[TranscriptHistoryEntry],
        allow_text_updates: bool,
        selected_rows: list[int],
        current_row: int | None,
        scroll_value: int,
    ) -> bool:
        changes = recent_entries_change_plan(
            self._history_entries, entries, allow_text_updates=allow_text_updates
        )
        if not changes:
            self._history_entries = entries
            self._finish_history_refresh(
                entries=entries,
                selected_rows=selected_rows,
                current_row=current_row,
                scroll_value=scroll_value,
            )
            return True
        if not self._history_entries and entries:
            return False

        self.history_list.setUpdatesEnabled(False)
        self.history_list.blockSignals(True)
        try:
            for change in reversed(changes):
                if change.kind == "delete":
                    self._remove_history_items(
                        change.previous_start,
                        change.previous_stop,
                    )
                elif change.kind == "insert":
                    self._insert_history_items(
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
                        self._update_history_item(row, entry)
                elif change.kind == "replace":
                    self._remove_history_items(
                        change.previous_start,
                        change.previous_stop,
                    )
                    self._insert_history_items(
                        change.previous_start,
                        entries[change.current_start : change.current_stop],
                    )
                else:
                    return False
        finally:
            self.history_list.blockSignals(False)
            self.history_list.setUpdatesEnabled(True)

        self._history_entries = entries
        mapped_current_rows = (
            map_recent_entry_rows(changes, [current_row])
            if current_row is not None and current_row >= 0
            else []
        )
        self._finish_history_refresh(
            entries=entries,
            selected_rows=map_recent_entry_rows(changes, selected_rows),
            current_row=mapped_current_rows[0] if mapped_current_rows else None,
            scroll_value=scroll_value,
        )
        return True

    def _remove_history_items(self, start: int, stop: int) -> None:
        for row in range(stop - 1, start - 1, -1):
            if 0 <= row < self.history_list.count():
                self.history_list.takeItem(row)

    def _insert_history_items(
        self,
        start: int,
        entries: list[TranscriptHistoryEntry],
    ) -> None:
        for entry in reversed(entries):
            self.history_list.insertItem(start, self._history_list_item(entry))

    def _update_history_item(self, row: int, entry: TranscriptHistoryEntry) -> None:
        item = self.history_list.item(row)
        if item is None:
            return
        replacement = self._history_list_item(entry)
        item.setText(replacement.text())
        item.setToolTip(replacement.toolTip())
        item.setData(QtCore.Qt.UserRole, entry)
        item.setSizeHint(replacement.sizeHint())

    def _finish_history_refresh(
        self,
        *,
        entries: list[TranscriptHistoryEntry],
        selected_rows: list[int],
        current_row: int | None,
        scroll_value: int,
    ) -> None:
        searching = bool(self.history_search_edit.text().strip())
        self._update_history_count_label(
            self._history_snapshot_total, len(entries) if searching else None
        )
        self._history_empty_notice.set_empty(
            not entries,
            text=(
                HISTORY_NO_MATCH_TEXT
                if searching and self._history_snapshot_total
                else HISTORY_EMPTY_TEXT
            ),
        )
        selected_row_set = {row for row in selected_rows if 0 <= row < len(entries)}
        restored_selection = False
        for row, entry in enumerate(entries):
            item = self.history_list.item(row)
            if item is None:
                continue
            item.setData(QtCore.Qt.UserRole, entry)
            item.setSelected(row in selected_row_set)
            if item.isSelected():
                restored_selection = True
        if current_row is not None and 0 <= current_row < self.history_list.count():
            self.history_list.setCurrentItem(
                self.history_list.item(current_row),
                QtCore.QItemSelectionModel.NoUpdate,
            )
        restore_vertical_scrollbar(self.history_list, scroll_value)
        if restored_selection:
            self._on_history_item_selected()
            return

        self.history_detail.clear()
        self.history_copy_button.setEnabled(False)
        self.history_edit_button.setEnabled(False)
        self.history_retranscribe_button.setEnabled(False)
        self.history_show_audio_button.setEnabled(False)
        self.history_delete_button.setEnabled(False)
        self._reset_history_copy_feedback()

    def _selected_history_items(self) -> list[QtWidgets.QListWidgetItem]:
        """Selected history items sorted by their row order in the list."""
        items = self.history_list.selectedItems()
        return sorted(items, key=self.history_list.row)

    def _selected_history_entries(self) -> list[TranscriptHistoryEntry]:
        entries: list[TranscriptHistoryEntry] = []
        for item in self._selected_history_items():
            entry = item.data(QtCore.Qt.UserRole)
            if entry is not None:
                entries.append(entry)
        return entries

    def _on_history_item_selected(self) -> None:
        entries = self._selected_history_entries()
        if not entries:
            self.history_copy_button.setEnabled(False)
            self.history_edit_button.setEnabled(False)
            self.history_retranscribe_button.setEnabled(False)
            self.history_show_audio_button.setEnabled(False)
            self.history_delete_button.setEnabled(False)
            self.history_detail.clear()
            self._reset_history_copy_feedback()
            return
        if len(entries) == 1:
            text = str(getattr(entries[0], "text", "") or "")
            has_audio = self._history_audio_path(entries[0]) is not None
            self.history_copy_button.setEnabled(bool(text))
            self.history_edit_button.setEnabled(bool(text))
            self.history_retranscribe_button.setEnabled(has_audio)
            self.history_show_audio_button.setEnabled(has_audio)
            self.history_detail.show_text(
                history_entry_key(
                    self._history_entries,
                    self.history_list.row(self._selected_history_items()[0]),
                ),
                text,
            )
        else:
            has_text = any(str(getattr(e, "text", "") or "") for e in entries)
            self.history_copy_button.setEnabled(has_text)
            # Editing is only meaningful for a single entry.
            self.history_edit_button.setEnabled(False)
            self.history_retranscribe_button.setEnabled(False)
            self.history_show_audio_button.setEnabled(False)
            self.history_detail.show_text(
                "selection", f"{len(entries)} entries selected."
            )
        self.history_delete_button.setEnabled(True)
        self._reset_history_copy_feedback()

    def _history_audio_path(self, entry: TranscriptHistoryEntry) -> Path | None:
        return resolve_history_audio_path(entry, self._last_recording_store)

    def _prepare_selected_history_retranscription(self) -> None:
        if self._import_progress_started_at is not None:
            self._set_history_status(self._HISTORY_IMPORT_BUSY_TEXT, error=True)
            return
        entries = self._selected_history_entries()
        if len(entries) != 1:
            return
        entry = entries[0]
        selection = resolve_history_audio(entry, self._last_recording_store)
        if selection is None:
            self._set_history_status(
                "The audio for this history entry is no longer available.",
                error=True,
            )
            self._on_history_item_selected()
            return

        self._close_import_file_dialog()
        engine_index = self.import_engine_combo.findData(entry.engine)
        if engine_index >= 0:
            self.import_engine_combo.setCurrentIndex(engine_index)
        model_index = self.import_model_combo.findData(entry.model)
        if model_index >= 0:
            self.import_model_combo.setCurrentIndex(model_index)
        self._set_selected_import_file(
            str(selection.path), expected_recording_id=selection.recording_id
        )
        self.import_result_label.setText(
            "History audio loaded. Choose the engine and model, then start "
            "transcription. The new result will be saved as a separate entry."
        )
        self.import_result_label.setStyleSheet("color: #555;")
        import_index = self.tabs.indexOf(self._import_tab)
        if import_index >= 0:
            self.tabs.setCurrentIndex(import_index)

    def _show_selected_history_audio_file(self) -> None:
        entries = self._selected_history_entries()
        if len(entries) != 1:
            return
        audio_path = self._history_audio_path(entries[0])
        if audio_path is None:
            self._set_history_status(
                "The audio for this history entry is no longer available.",
                error=True,
            )
            self._on_history_item_selected()
            return
        reveal_path_in_file_manager(audio_path)

    def _copy_selected_history(self) -> None:
        text = join_recent_entries_for_clipboard(self._selected_history_entries())
        if not text or not copy_text(text):
            return
        self._flash_history_copy_feedback()

    def _on_history_item_double_clicked(
        self,
        item: QtWidgets.QListWidgetItem,
    ) -> None:
        """Copy the double-clicked entry's transcript to the clipboard."""
        entry = item.data(QtCore.Qt.UserRole)
        text = str(getattr(entry, "text", "") or "")
        if not text or not copy_text(text):
            return
        self._flash_history_copy_feedback()

    def _flash_history_copy_feedback(self) -> None:
        self.history_copy_button.setText("Copied")
        set_button_feedback_state(self.history_copy_button, "success")
        self._history_copy_feedback_timer.start()

    def _edit_selected_history(self) -> None:
        entries = self._selected_history_entries()
        if len(entries) != 1:
            return
        entry = entries[0]
        if entry is None:
            return
        current_text = str(getattr(entry, "text", "") or "")
        next_text = TranscriptEditDialog.get_text(self, current_text)
        if next_text is None or next_text == current_text:
            return
        try:
            updated = self._history_store.update_entry_text(entry, next_text)
        except Exception as exc:
            # A store that could not read its file refuses to write it
            # (`persistence.StoreUnavailableError`). Unguarded that escaped
            # into the Qt slot, whose traceback goes to a stderr a windowed
            # build does not have, so the button did nothing at all. This tab
            # reports through its own status label rather than a popup.
            self._set_history_status(str(exc), error=True)
            return
        if updated <= 0:
            self._set_history_status(
                "Selected history entry was not found.", error=True
            )
            return
        notify_history_edit(self._controller, entry, next_text)
        self._set_history_status("")
        self._refresh_history_list(force=True)

    def _delete_selected_history(self) -> None:
        entries = self._selected_history_entries()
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
            "Delete history entries" if count > 1 else "Delete history entry",
            prompt,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return
        try:
            removed = self._history_store.delete_entries(entries)
        except Exception as exc:
            # See `_edit_selected_history`: the confirmation was given and
            # nothing was deleted.
            self._set_history_status(str(exc), error=True)
            return
        if removed <= 0:
            self._set_history_status(
                "Selected history entries were not found.", error=True
            )
            return
        self._set_history_status("")
        self._refresh_history_list(force=True)

    def _reset_history_copy_feedback(self) -> None:
        self.history_copy_button.setText("Copy selected")
        set_button_feedback_state(self.history_copy_button, None)
