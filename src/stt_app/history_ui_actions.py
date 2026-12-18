"""Shared transcript-history UI flows for the History dialog and Settings History tab.

Both surfaces expose the same export/import/clear/edit actions against a
``TranscriptHistoryStore`` but differ in how they present success feedback and how
they track/persist the active history limit. This module holds the flow logic exactly
once; each caller only supplies the small bits that differ (feedback presentation,
limit persistence, limit widget updates).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unicodedata import normalize

from PySide6 import QtCore, QtGui, QtWidgets

from .config import ENGINE_LABELS
from .persistence import StoreUnavailableError
from .settings_dialog_helpers import local_model_short_label
from .transcript_history import (
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
    edited_entry,
)

# One name for the stored-entries limit on both History surfaces.
HISTORY_LIMIT_LABEL = "History Limit"

# Shown over the empty transcript list on both History surfaces.
HISTORY_EMPTY_TEXT = "No transcripts yet. They appear here after your first dictation."
HISTORY_NO_MATCH_TEXT = "No matching transcripts. Clear the search to see history."

_LOCAL_ENGINE = "local"


def history_engine_label(engine: str) -> str:
    """The engine as the pickers name it, without the parenthetical ("Local")."""
    label = ENGINE_LABELS.get(engine, engine)
    return label.split(" (", 1)[0].strip() or label


def history_model_label(engine: str, model: str) -> str:
    """The model as the pickers name it.

    Only local models have a name apart from their id; a remote model's id is
    what its picker shows.
    """
    return local_model_short_label(model) if engine == _LOCAL_ENGINE else model


# The widest a model id gets in a History row. A custom endpoint's or an
# OpenRouter id runs to 60 characters; in the History dialog's Model column
# (sized to its content) it widened the column and squeezed the Text column,
# and in the Settings list it pushed the preview out of the row.
HISTORY_MODEL_LABEL_MAX_CHARS = 32
_ELLIPSIS = "…"


def history_model_column_label(engine: str, model: str) -> str:
    """`history_model_label` for a row: at most `HISTORY_MODEL_LABEL_MAX_CHARS`.

    A longer id keeps both ends and loses its middle, because the end of an id
    carries what tells two apart (a quantisation, a version) and the start the
    vendor. The whole id is `history_entry_tooltip`.
    """
    label = history_model_label(engine, model)
    if len(label) <= HISTORY_MODEL_LABEL_MAX_CHARS:
        return label
    tail = (HISTORY_MODEL_LABEL_MAX_CHARS - 1) // 2
    head = HISTORY_MODEL_LABEL_MAX_CHARS - 1 - tail
    return f"{label[:head]}{_ELLIPSIS}{label[len(label) - tail :]}"


def history_entry_tooltip(entry: TranscriptHistoryEntry) -> str:
    """Engine and the whole model id, for the row whose model id is shortened."""
    engine = history_engine_label(entry.engine)
    model = history_model_label(entry.engine, entry.model)
    return f"{engine} / {model}" if model else engine


def history_entry_key(
    entries: list[TranscriptHistoryEntry], row: int
) -> tuple[TranscriptHistoryEntry, int]:
    """What tells one History row from another, whatever its text says.

    The row's entry with the text blanked (an edit changes only the text, so the
    edited entry is still the same entry), plus how many rows above it carry the
    same remaining fields: two dictations in one second with one engine and
    model are otherwise the same, text apart, and are not the same entry.
    """
    blank = replace(entries[row], text="")
    earlier = sum(1 for other in entries[:row] if replace(other, text="") == blank)
    return (blank, earlier)


class HistoryDetailPane(QtWidgets.QPlainTextEdit):
    """The read-only transcript pane under a History list.

    It remembers which entry it shows, not which text. Showing the same entry
    again keeps the reader's place in a long transcript: switching back to the
    window, a refresh, or a delete elsewhere in the list select the entry anew,
    and `setPlainText` scrolls to the top even for identical text. An edit of
    the shown entry changes its text and keeps the place as far as the new text
    reaches. Another entry starts at the top, also when its text is identical.
    """

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._shown_key: object = None

    def show_text(self, key: object, text: str) -> None:
        """Show `text` as the transcript of the entry named by `key`."""
        if key != self._shown_key:
            self._shown_key = key
            self.setPlainText(text)
            return
        if self.toPlainText() == text:
            return
        bar = self.verticalScrollBar()
        scrolled = bar.value()
        self.setPlainText(text)
        bar.setValue(min(scrolled, bar.maximum()))

    def clear(self) -> None:
        """Show nothing, and forget the entry so the next one starts at the top."""
        self._shown_key = None
        super().clear()


def notify_history_edit(
    controller: object | None, entry: TranscriptHistoryEntry, text: str
) -> None:
    """Tell the controller that a history editor saved ``text`` into ``entry``.

    A result that was not inserted -- a waiting-insert row, the overlay's
    Insert offer, a result still in the paste queue -- then pastes the
    edited text (owner's rule 2026-10-09). Both editors write the store
    themselves; without this the controller kept pasting the old text.
    """
    notify = getattr(controller, "on_history_entry_edited", None)
    if callable(notify):
        notify(entry, edited_entry(entry, text))


class _HistorySearchEdit(QtWidgets.QLineEdit):
    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        super().keyPressEvent(event)
        if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            # Keep Enter in the live filter so the dialog's default button stays idle.
            event.accept()


def add_history_search(layout: QtWidgets.QVBoxLayout) -> QtWidgets.QLineEdit:
    """Add the same labeled filter above each transcript list."""
    search = _HistorySearchEdit()
    search.setPlaceholderText("Word or phrase")
    search.setClearButtonEnabled(True)
    label = QtWidgets.QLabel("Search transcripts")
    label.setBuddy(search)
    search.setAccessibleName(label.text())
    row = QtWidgets.QHBoxLayout()
    row.addWidget(label)
    row.addWidget(search, 1)
    layout.addLayout(row)
    return search


def _searchable_history_text(text: str) -> str:
    folded = normalize("NFC", text).casefold()
    return " ".join(normalize("NFC", folded).split())


def visible_history_entries(
    entries: list[TranscriptHistoryEntry], limit: int, search: str
) -> list[TranscriptHistoryEntry]:
    """Filter full transcripts in existing order, independent of the display limit."""
    query = _searchable_history_text(search)
    if not query:
        return entries[:limit] if limit else entries
    return [entry for entry in entries if query in _searchable_history_text(entry.text)]


def format_history_count_label(
    total: int, limit: int, *, matches: int | None = None
) -> str:
    """Summarize the stored entries or the current search results."""
    count = int(total)
    noun = "entry" if count == 1 else "entries"
    if matches is not None:
        match_noun = "match" if matches == 1 else "matches"
        return f"{matches} {match_noun} · {count} stored {noun}"
    if limit == 0:
        return f"{count} {noun} stored (no limit)"
    if count <= limit:
        return f"{count} {noun} stored (limit {limit})"
    return f"{count} {noun} stored (limit {limit}); showing only the latest"


def history_limit_is_reduced(current: int, requested: int) -> bool:
    return requested > 0 and (current == 0 or requested < current)


def confirm_history_limit_reduction(
    parent: QtWidgets.QWidget, history_store: TranscriptHistoryStore, limit: int
) -> int | None:
    """Count the full history for a retention change, or return None on Cancel."""
    count = len(history_store.load_for_edit())
    to_delete = count - limit
    if to_delete <= 0:
        return count
    answer = QtWidgets.QMessageBox.question(
        parent,
        "Reduce history size",
        (
            f"Reducing the history limit to {limit} will delete "
            f"{to_delete} oldest entr{'y' if to_delete == 1 else 'ies'}.\n\n"
            "Do you want to continue?"
        ),
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        QtWidgets.QMessageBox.No,
    )
    return count if answer == QtWidgets.QMessageBox.Yes else None


def require_confirmed_history_reduction(
    history_store: TranscriptHistoryStore,
    current_limit: int,
    requested_limit: int,
    confirmed_count: int | None,
) -> None:
    """Reject a reduction that would remove more rows than the user approved."""
    if not history_limit_is_reduced(current_limit, requested_limit):
        return
    if len(history_store.load_for_edit()) > max(requested_limit, confirmed_count or 0):
        raise StoreUnavailableError(
            "History changed before the new limit could be saved. Please try again."
        )


def history_import_dialog_dir(history_store: TranscriptHistoryStore) -> str:
    """Default directory for the import file picker: the history store's own folder."""
    path = history_store.path.parent
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return str(Path.home() / "Documents")
    return str(path)


def prompt_import_overflow(
    parent: QtWidgets.QWidget,
    *,
    import_count: int,
    free_slots: int,
    max_items: int,
) -> str:
    """Ask how to handle an import that exceeds the free slots under the active limit.

    Returns ``"free"`` (import only the free slots), ``"unlimited"`` (switch the limit
    to unlimited and import everything), or ``"cancel"``.
    """
    box = QtWidgets.QMessageBox(parent)
    box.setWindowTitle("Import exceeds history size")
    box.setIcon(QtWidgets.QMessageBox.Question)
    box.setText(
        f"Import contains {import_count} entries, but only {free_slots} "
        f"slot{'s' if free_slots != 1 else ''} are free "
        f"(current max: {max_items})."
    )
    box.setInformativeText(
        "Choose whether to import only free slots or switch to unlimited storage."
    )
    free_button = box.addButton(
        f"Import only {free_slots}",
        QtWidgets.QMessageBox.AcceptRole,
    )
    unlimited_button = box.addButton(
        "Import all and set unlimited",
        QtWidgets.QMessageBox.DestructiveRole,
    )
    cancel_button = box.addButton(QtWidgets.QMessageBox.Cancel)
    box.setDefaultButton(free_button)
    box.exec()
    clicked = box.clickedButton()
    if clicked == free_button:
        return "free"
    if clicked == unlimited_button:
        return "unlimited"
    if clicked == cancel_button:
        return "cancel"
    return "cancel"


def run_history_export(
    parent: QtWidgets.QWidget,
    history_store: TranscriptHistoryStore,
    *,
    on_exported: Callable[[int, str], None],
) -> None:
    """Prompt for a destination file and export the full transcript history to it.

    ``on_exported`` receives the exported entry count and the destination path and is
    responsible for presenting success feedback (callers differ here: the dialog pops
    an information box, the Settings tab uses its inline status label). Export
    failures always show a warning box.
    """
    suggested = (
        Path.home()
        / "Documents"
        / f"dictation_history_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"  # noqa: DTZ005 (local time names a file the user saves)
    )
    path, _filter = QtWidgets.QFileDialog.getSaveFileName(
        parent,
        "Export full transcript history",
        str(suggested),
        "JSON files (*.json);;All files (*)",
    )
    if not path:
        return

    try:
        count = history_store.export_to_file(Path(path))
    except Exception as exc:
        QtWidgets.QMessageBox.warning(
            parent,
            "Export failed",
            f"Failed to export transcript history: {exc}",
        )
        return

    on_exported(count, path)


def run_history_import(
    parent: QtWidgets.QWidget,
    history_store: TranscriptHistoryStore,
    *,
    dialog_dir: str,
    load_limit: Callable[[], int],
    prompt_overflow: Callable[..., str],
    persist_limit: Callable[[int], bool],
    set_limit_widget: Callable[[int], None],
    on_imported: Callable[[str, int], None],
) -> None:
    """Prompt for a file and import transcript history entries from it.

    ``prompt_overflow`` is called with ``import_count``, ``free_slots`` and
    ``max_items`` keyword arguments (see :func:`prompt_import_overflow`) and must
    return ``"free"``, ``"unlimited"`` or ``"cancel"``. ``persist_limit`` persists a
    new history limit (used only when the user switches to unlimited) and returns
    whether the persist succeeded. ``set_limit_widget`` updates the caller's limit
    spin box without re-triggering its own change handler. ``load_limit`` reads
    the committed limit even while a dialog holds unsaved or stale settings.
    ``on_imported`` receives the result message and the limit used for the append.
    """
    path, _filter = QtWidgets.QFileDialog.getOpenFileName(
        parent,
        "Import transcript history",
        dialog_dir,
        "JSON files (*.json);;All files (*)",
    )
    if not path:
        return

    try:
        imported_entries = history_store.import_from_file(Path(path))
    except ValueError as exc:
        QtWidgets.QMessageBox.warning(parent, "Import failed", str(exc))
        return

    if not imported_entries:
        QtWidgets.QMessageBox.information(
            parent,
            "No entries found",
            "The selected file does not contain importable transcript entries.",
        )
        return

    confirmed_count = len(imported_entries)
    saved_unlimited_limit = False
    try:
        active_limit = load_limit()
        if active_limit > 0:
            current_count = len(history_store.load_for_edit())
            free_slots = max(0, active_limit - current_count)
            if confirmed_count > free_slots:
                decision = prompt_overflow(
                    import_count=confirmed_count,
                    free_slots=free_slots,
                    max_items=active_limit,
                )
                if decision == "free":
                    confirmed_count = free_slots
                elif decision == "unlimited":
                    # The history could have become unavailable during the prompt.
                    history_store.load_for_edit()
                    if not persist_limit(0):
                        return
                    saved_unlimited_limit = True
                    set_limit_widget(0)
                else:
                    return
                active_limit = load_limit()

        imported_count = history_store.append_import_entries(
            imported_entries,
            max_items=active_limit,
            confirmed_count=confirmed_count,
        )
    except Exception as exc:
        message = str(exc)
        if saved_unlimited_limit:
            message += "\n\nThe history limit was saved as unlimited."
        QtWidgets.QMessageBox.warning(parent, "Import failed", message)
        return

    if imported_count < confirmed_count:
        message = (
            f"Imported {imported_count} of {confirmed_count} requested "
            f"entr{'y' if confirmed_count == 1 else 'ies'}. "
            "History has no more room under the current limit."
        )
    else:
        message = (
            f"Imported {imported_count} entr{'y' if imported_count == 1 else 'ies'}."
        )
    on_imported(message, active_limit)


def run_history_clear(
    parent: QtWidgets.QWidget,
    history_store: TranscriptHistoryStore,
    *,
    on_cleared: Callable[[], None],
) -> None:
    """Confirm and clear the entire transcript history."""
    try:
        snapshot = history_store.snapshot_for_clear()
        count, backup = map(len, snapshot)
    except OSError as exc:
        QtWidgets.QMessageBox.warning(parent, "Clear failed", str(exc))
        return
    if not count and not backup:
        QtWidgets.QMessageBox.information(
            parent,
            "History is empty",
            "There are no history entries to clear.",
        )
        return
    answer = QtWidgets.QMessageBox.question(
        parent,
        "Clear history",
        (
            "The history is empty, but its backup still contains "
            f"{backup} recoverable entr{'y' if backup == 1 else 'ies'}. "
            "Permanently clear the backup?"
        )
        if backup
        else (
            "This will permanently clear your entire transcript history "
            f"({count} entr{'y' if count == 1 else 'ies'}).\n\nContinue?"
        ),
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        QtWidgets.QMessageBox.No,
    )
    if answer != QtWidgets.QMessageBox.Yes:
        return

    try:
        history_store.clear(expected_snapshot=snapshot)
    except Exception as exc:
        QtWidgets.QMessageBox.warning(parent, "Clear failed", str(exc))
        return
    on_cleared()
