from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6 import QtCore, QtTest, QtWidgets

from stt_app import clipboard_copy, history_dialog
from stt_app.config import DEFAULT_HISTORY_MAX_ITEMS
from stt_app.history_dialog import HistoryDialog
from stt_app.persistence import backup_path
from stt_app.settings_store import AppSettings, SettingsStore
from stt_app.transcript_history import TranscriptHistoryEntry, TranscriptHistoryStore


class _FakeClipboard:
    def __init__(self) -> None:
        self.value = ""

    def setText(self, text: str) -> None:
        self.value = text

    def text(self) -> str:
        return self.value


def _entry(text: str) -> TranscriptHistoryEntry:
    return TranscriptHistoryEntry.new(
        text=text,
        engine="local",
        model="small",
        mode="batch",
    )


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


def test_copy_selected_button_shows_feedback(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    alpha = _entry("alpha")
    beta = _entry("beta")
    history_store.save([alpha, beta])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    clipboard = _FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    assert dialog._copy_button.minimumWidth() >= dialog._copy_button.sizeHint().width()
    dialog._table.selectRow(0)
    # The reset is the dialog's own single-shot timer (1000 ms in the app);
    # a short interval proves it fires without the test sitting out a second.
    dialog._copy_feedback_timer.setInterval(50)
    dialog._copy_button.click()

    assert clipboard.text() == "beta"
    assert dialog._copy_button.text() == "Copied"
    for _ in range(300):
        if dialog._copy_button.text() == "Copy selected":
            break
        QtTest.QTest.qWait(10)
    assert dialog._copy_button.text() == "Copy selected"
    _ = app


def test_history_dialog_formats_utc_display_timezone(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(
        [
            TranscriptHistoryEntry(
                created_at="2026-06-24T16:45:00+00:00",
                text="alpha",
                engine="local",
                model="small",
                mode="batch",
            )
        ]
    )
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(display_timezone="utc"))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    assert dialog._table.item(0, 0).text() == "2026-06-24 16:45:00 UTC"
    _ = app


def test_delete_selected_button_removes_entry(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    alpha = _entry("alpha")
    beta = _entry("beta")
    history_store.save([alpha, beta])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    alpha_item = dialog._table.item(1, 3)
    dialog._table.selectRow(0)

    dialog._delete_button.click()

    assert [entry.text for entry in history_store.load()] == ["alpha"]
    assert dialog._table.rowCount() == 1
    assert dialog._table.item(0, 3) is alpha_item
    _ = app


def test_multiselect_copy_joins_selected_entries(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha"), _entry("beta"), _entry("gamma")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    clipboard = _FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog._select_rows([0, 1])

    assert dialog._detail.toPlainText() == "2 entries selected."
    assert dialog._edit_button.isEnabled() is False

    dialog._copy_button.click()

    assert clipboard.text() == "beta\n\ngamma"
    assert dialog._copy_button.text() == "Copied"
    _ = app


def test_multiselect_delete_removes_selected_entries(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha"), _entry("beta"), _entry("gamma")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog._select_rows([0, 1])
    dialog._delete_button.click()

    assert [entry.text for entry in history_store.load()] == ["alpha"]
    _ = app


def test_history_dialog_can_defer_initial_reload(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
        autoload=False,
    )

    assert dialog._table.rowCount() == 0
    dialog.reload()
    assert dialog._table.rowCount() == 1
    _ = app


def test_reducing_limit_confirms_and_trims(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("one"), _entry("two"), _entry("three")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=3))
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    newest_item = dialog._table.item(0, 3)
    dialog._max_items_spin.setValue(2)

    assert history_store.count() == 2
    assert settings_store.load().history_max_items == 2
    assert dialog._table.rowCount() == 2
    assert dialog._table.item(0, 3) is newest_item
    _ = app


def test_reducing_limit_rechecks_the_count_after_confirmation(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history = TranscriptHistoryStore(tmp_path / "history.json")
    history.save([_entry("one"), _entry("two"), _entry("three")])
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(AppSettings(history_max_items=20))
    dialog = HistoryDialog(history, settings)
    warnings = _record_message_boxes(monkeypatch)

    def confirm(*_args):
        history.add_entry(_entry("finished during confirmation"), max_items=20)
        return QtWidgets.QMessageBox.Yes

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", confirm)
    dialog._max_items_spin.setValue(2)

    assert settings.load().history_max_items == dialog._max_items_spin.value() == 20
    assert history.count() == 4
    assert "History changed" in warnings[0][1]
    _ = app


def test_a_recovered_history_can_be_reduced_to_the_default_after_confirmation(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    history = TranscriptHistoryStore()
    entries = [
        _entry(f"Entry {index}") for index in range(DEFAULT_HISTORY_MAX_ITEMS + 1)
    ]
    history.save(entries)
    settings = SettingsStore()
    dialog = HistoryDialog(history, settings)
    answers = iter([QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.Yes])
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "question", lambda *args, **kwargs: next(answers)
    )

    dialog._max_items_spin.setValue(DEFAULT_HISTORY_MAX_ITEMS)
    assert dialog._max_items_spin.value() == 0
    assert history.load() == entries

    dialog._max_items_spin.setValue(DEFAULT_HISTORY_MAX_ITEMS)
    assert settings.load().history_max_items == DEFAULT_HISTORY_MAX_ITEMS
    assert history.load() == entries[1:]
    assert backup_path(history.path).read_bytes() == history.path.read_bytes()


def test_typing_larger_limit_does_not_confirm_intermediate_digits(
    monkeypatch,
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry(f"entry-{index}") for index in range(224)])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=224))

    def fail_question(*_args, **_kwargs):
        raise AssertionError("Limit confirmation must wait for the committed value")

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", fail_question)

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog.show()
    app.processEvents()

    spin_editor = dialog._max_items_spin.lineEdit()
    dialog._max_items_spin.setFocus()
    spin_editor.selectAll()
    QtTest.QTest.keyClicks(spin_editor, "300")
    app.processEvents()

    assert settings_store.load().history_max_items == 224
    assert history_store.count() == 224

    QtTest.QTest.keyClick(spin_editor, QtCore.Qt.Key_Return)
    app.processEvents()

    assert settings_store.load().history_max_items == 300
    assert history_store.count() == 224
    _ = app


def test_import_does_not_inspect_audio_from_the_imported_entry(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    import_path = tmp_path / "import.json"
    referenced_file = tmp_path / "unrelated.wav"
    import_path.write_text(
        json.dumps(
            [
                {
                    "text": "Imported transcript",
                    "source_audio_path": str(referenced_file),
                    "source_recording_id": "synthetic-recording-id",
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *_args, **_kwargs: (str(import_path), "JSON files (*.json)"),
    )
    _record_message_boxes(monkeypatch, kind="information")
    inspected = []
    original_is_file = Path.is_file

    def is_file(path, *args, **kwargs):
        if path == referenced_file:
            inspected.append(path)
            return True
        return original_is_file(path, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)
    dialog = HistoryDialog(history_store, settings_store)
    dialog._import_history()

    assert dialog._selected_entries()[0].text == "Imported transcript"
    assert inspected == []
    assert not dialog._show_audio_button.isEnabled()
    _ = app


def test_import_overflow_can_switch_to_unlimited(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("old-1"), _entry("old-2")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=2))

    import_file = tmp_path / "import.json"
    import_file.write_text(
        json.dumps(
            [
                {
                    "created_at": "2026-03-03T00:00:00+00:00",
                    "text": "new-1",
                    "engine": "local",
                    "model": "small",
                    "mode": "batch",
                },
                {
                    "created_at": "2026-03-03T00:00:01+00:00",
                    "text": "new-2",
                    "engine": "local",
                    "model": "small",
                    "mode": "batch",
                },
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(import_file), "JSON files (*.json)"),
    )
    monkeypatch.setattr(
        HistoryDialog,
        "_prompt_import_overflow",
        lambda *args, **kwargs: "unlimited",
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Ok,
    )

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog._import_history()

    assert settings_store.load().history_max_items == 0
    assert history_store.count() == 4
    _ = app


def test_history_dialog_window_has_native_minimize_button(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    flags = dialog.windowFlags()
    assert bool(flags & QtCore.Qt.Window)
    assert bool(flags & QtCore.Qt.WindowSystemMenuHint)
    assert bool(flags & QtCore.Qt.WindowMinimizeButtonHint)
    assert bool(flags & QtCore.Qt.WindowMaximizeButtonHint)
    assert bool(flags & QtCore.Qt.WindowCloseButtonHint)
    _ = app


def test_history_dialog_opens_with_roomier_default_size(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    assert dialog.size().width() >= 1040
    assert dialog.size().height() >= 660
    assert dialog.minimumSize().width() >= 700
    assert dialog.minimumSize().height() >= 460
    _ = app


def test_history_dialog_uses_compact_table_rows(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    expected = max(dialog.fontMetrics().height() + 4, 18)
    assert dialog._table.verticalHeader().defaultSectionSize() == expected
    _ = app


def test_history_dialog_reload_preserves_selected_entry_and_scroll(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry(f"entry {index}") for index in range(30)])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=50))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    row_height = dialog._table.verticalHeader().defaultSectionSize()
    dialog._table.setFixedHeight(row_height * 5)
    dialog.show()
    app.processEvents()

    dialog._table.selectRow(10)
    expected_entry = dialog._entries[10]
    scroll_bar = dialog._table.verticalScrollBar()
    scroll_bar.setValue(scroll_bar.maximum())
    scroll_before = scroll_bar.value()

    dialog.reload()

    selected = dialog._table.selectionModel().selectedRows()
    assert len(selected) == 1
    assert dialog._entries[selected[0].row()] == expected_entry
    if scroll_before > 0:
        assert dialog._table.verticalScrollBar().value() == scroll_before
    _ = app


def test_history_dialog_refresh_skips_unchanged_history(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    alpha = _entry("alpha")
    beta = _entry("beta")
    history_store.save([alpha, beta])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    original_item = dialog._table.item(0, 3)

    dialog.reload()

    assert dialog._table.item(0, 3) is original_item
    _ = app


def test_history_dialog_activation_forces_refresh(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    refresh_calls: list[bool] = []
    monkeypatch.setattr(dialog, "isActiveWindow", lambda: True)
    monkeypatch.setattr(
        dialog,
        "reload",
        lambda force=False: refresh_calls.append(bool(force)),
    )

    dialog.changeEvent(QtCore.QEvent(QtCore.QEvent.ActivationChange))

    assert refresh_calls == [True]
    _ = app


def test_history_dialog_refresh_prepends_new_entries_without_rebuilding_old_rows(
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    alpha = _entry("alpha")
    beta = _entry("beta")
    history_store.save([alpha, beta])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    beta_item = dialog._table.item(0, 3)

    history_store.save([alpha, beta, _entry("gamma")])
    dialog.reload()

    assert dialog._table.item(0, 3).text() == "gamma"
    assert dialog._table.item(1, 3) is beta_item
    _ = app


def test_history_dialog_edit_updates_row_without_rebuilding_other_rows(
    monkeypatch,
    tmp_path,
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    alpha = _entry("alpha")
    beta = _entry("beta")
    history_store.save([alpha, beta])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    monkeypatch.setattr(
        "stt_app.history_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: "beta edited",
    )

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    alpha_item = dialog._table.item(1, 3)
    dialog._table.selectRow(0)

    dialog._edit_button.click()

    assert dialog._table.item(0, 3).text() == "beta edited"
    assert dialog._table.item(1, 3) is alpha_item
    _ = app


class _EditListener:
    """Stands in for the controller: records `on_history_entry_edited`."""

    def __init__(self):
        self.edits = []

    def on_history_entry_edited(self, original, updated):
        self.edits.append((original, updated))


def test_history_dialog_edit_tells_the_controller(monkeypatch, tmp_path):
    """A result that was not inserted pastes the edited text, which the
    controller only knows when the editor tells it (owner's rule 2026-10-09)."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    beta = _entry("beta")
    history_store.save([beta])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    monkeypatch.setattr(
        "stt_app.history_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: " beta edited ",
    )
    listener = _EditListener()
    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
        controller=listener,
    )
    dialog._table.selectRow(0)

    dialog._edit_button.click()

    assert [(old.text, new.text) for old, new in listener.edits] == [
        ("beta", "beta edited")
    ]
    assert listener.edits[0][1] == history_store.load()[0]
    _ = app


def test_history_dialog_uses_vertical_splitter(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    assert dialog._splitter.orientation() == QtCore.Qt.Vertical
    assert dialog._splitter.childrenCollapsible() is False
    assert dialog._splitter.widget(0) is dialog._table
    assert dialog._splitter.widget(1) is dialog._detail
    _ = app


def test_increasing_limit_updates_label_without_rebuilding_table(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha"), _entry("beta")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=2))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    def fail_reload():
        raise AssertionError("Increasing above stored count should not reload table")

    dialog.reload = fail_reload
    dialog._max_items_spin.setValue(3)

    assert settings_store.load().history_max_items == 3
    assert dialog._history_count_label.text() == ("2 entries stored (limit 3)")
    assert dialog._table.rowCount() == 2
    _ = app


def test_import_defaults_to_history_store_directory(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "data" / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    captured = {}

    def fake_get_open_file_name(_parent, _title, directory, _filter):
        captured["directory"] = directory
        return "", ""

    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        fake_get_open_file_name,
    )

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog._import_history()

    assert captured["directory"] == str(history_store.path.parent)
    assert history_store.path.parent.is_dir()
    _ = app


def test_history_table_shows_preview_but_detail_keeps_full_text(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    long_text = "word " * 1000
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry(long_text)])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    assert dialog._table.item(0, 3).text().endswith("...")
    assert len(dialog._table.item(0, 3).text()) < len(long_text)
    assert dialog._detail.toPlainText() == long_text
    _ = app


def test_history_dialog_uses_app_window_icon(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    assert dialog.windowIcon().isNull() is False
    _ = app


def test_double_click_copies_entry_to_clipboard(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha"), _entry("beta")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))

    clipboard = _FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )

    dialog._table.itemDoubleClicked.emit(dialog._table.item(1, 0))

    assert clipboard.text() == dialog._entries[1].text
    assert dialog._copy_button.text() == "Copied"
    _ = app


def test_import_only_free_slots_keeps_the_newest_entries(monkeypatch, tmp_path):
    """ "Import only N" took the front of the file, which is the oldest N.

    An export is written in store order and the store is ordered oldest-first,
    so the choice kept the oldest entries and dropped the newest -- the
    opposite of what a limit means everywhere else in the app, and precisely
    the entries the next trim deletes first. Measured on a six-entry export
    with two free slots: January and February were imported while
    `apply_max_items(2)` on the same entries keeps May and June.

    The selection is by timestamp, not by position: an imported file is
    exactly where position stops being a proxy for time.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("already-here")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=3))

    import_file = tmp_path / "import.json"
    import_file.write_text(
        json.dumps(
            [
                {
                    "created_at": f"2026-0{month}-01T09:00:00+00:00",
                    "text": f"month-{month}",
                    "engine": "local",
                    "model": "small",
                    "mode": "batch",
                }
                # Deliberately not in chronological order: a slice of either
                # end of the *file* is only ever a proxy for time, and an
                # imported file is where that proxy fails. Newest here are
                # months 5 and 6, and neither sits at an end.
                for month in (6, 2, 5, 1, 4, 3)
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(import_file), "JSON files (*.json)"),
    )
    monkeypatch.setattr(
        HistoryDialog, "_prompt_import_overflow", lambda *args, **kwargs: "free"
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        lambda *args, **kwargs: QtWidgets.QMessageBox.Ok,
    )

    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog._import_history()

    imported = {entry.text for entry in history_store.load()} - {"already-here"}
    assert imported == {"month-5", "month-6"}, (
        f"the oldest entries were imported instead of the newest: {sorted(imported)}"
    )
    _ = app


@pytest.mark.parametrize("concurrent_entries", [1, 2])
def test_import_only_free_slots_preserves_dictations_saved_during_confirmation(
    monkeypatch, tmp_path, concurrent_entries
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    history_store.add_entry(_entry("already-here"), max_items=3)
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=3))
    import_store = TranscriptHistoryStore(tmp_path / "import.json")
    import_store.save(
        [
            TranscriptHistoryEntry(
                f"2099-01-0{day}T00:00:00+00:00",
                f"incoming-{day}",
                "local",
                "small",
                "batch",
            )
            for day in (3, 1, 2)
        ]
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *_args: (str(import_store.path), "JSON files (*.json)"),
    )
    dialog = HistoryDialog(history_store, settings_store)
    shown = _record_message_boxes(monkeypatch, kind="information")

    def confirm(*, import_count, free_slots, max_items):
        assert (import_count, free_slots, max_items) == (3, 2, 3)
        dictation_store = TranscriptHistoryStore(history_store.path)
        for index in range(concurrent_entries):
            dictation_store.add_entry(_entry(f"dictation-{index}"), max_items=3)
        return "free"

    monkeypatch.setattr(dialog, "_prompt_import_overflow", confirm)

    dialog._import_history()

    expected_texts = ["already-here"]
    expected_texts.extend(f"dictation-{i}" for i in range(concurrent_entries))
    if concurrent_entries == 1:
        expected_texts.append("incoming-3")
    assert [entry.text for entry in history_store.load()] == expected_texts
    assert len(shown) == 1
    assert f"Imported {2 - concurrent_entries} of 2" in shown[0][1]
    _ = app


def test_history_import_uses_the_committed_limit_when_the_dialog_stays_open(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(tmp_path / "history.json")
    history_store.add_entry(_entry("already-here"), max_items=2)
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=2))
    dialog = HistoryDialog(history_store, settings_store)
    settings_store.save(AppSettings(history_max_items=4))
    import_store = TranscriptHistoryStore(tmp_path / "import.json")
    import_store.save([_entry("incoming-1"), _entry("incoming-2")])
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *_args: (str(import_store.path), "JSON files (*.json)"),
    )
    shown = _record_message_boxes(monkeypatch, kind="information")
    prompts = []

    def cancel(*, free_slots, **_kwargs):
        prompts.append(free_slots)
        return "cancel"

    monkeypatch.setattr(dialog, "_prompt_import_overflow", cancel)

    dialog._import_history()

    assert prompts == []
    assert history_store.count() == 3
    assert dialog._max_items_spin.value() == 4
    assert dialog._history_count_label.text() == "3 entries stored (limit 4)"
    assert "Imported 2 entries" in shown[0][1]
    _ = app


# -- A store that refuses reaches the user, not a dead button -----------------
#
# `StoreUnavailableError` is raised on the Qt thread by every read-modify-write
# path of the history store. Unguarded it escapes into the slot, where a
# windowed build prints the traceback nowhere: the button does nothing at all,
# twice in a row, and the user has no way to tell a refusal from a bug. Each of
# these drives one call site through the widget the user actually presses.


def _record_message_boxes(monkeypatch, *, kind="warning") -> list[tuple[str, str]]:
    """Collect `(title, text)` of each matching message box instead of showing it.

    `tests/conftest.py` blocks the `QMessageBox` statics outright -- an
    unstubbed modal hangs a run rather than failing it -- so a test that drives
    a reporting path has to patch the static and read what it was handed.
    """
    shown: list[tuple[str, str]] = []

    def record(_parent, title, text, *_args, **_kwargs):
        shown.append((str(title), str(text)))
        return QtWidgets.QMessageBox.Ok

    monkeypatch.setattr(QtWidgets.QMessageBox, kind, record)
    return shown


def test_open_recordings_folder_warns_when_default_is_blocked(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings_store = SettingsStore()
    archive = settings_store.path.parent / "recordings"
    archive.write_bytes(b"not a directory")
    shown = _record_message_boxes(monkeypatch)
    dialog = HistoryDialog(TranscriptHistoryStore(), settings_store)

    dialog._open_recordings_button.click()

    [(title, message)] = shown
    assert title == "Recordings folder"
    assert str(archive) in message
    assert "Settings > Audio" in message
    assert archive.read_bytes() == b"not a directory"
    _ = app


def test_open_recordings_folder_creates_default_and_uses_a_new_setting(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings_store = SettingsStore()
    archive = settings_store.path.parent / "recordings"
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    opened = []

    def open_directory(path):
        opened.append(path)
        return True

    monkeypatch.setattr(history_dialog, "open_directory", open_directory)
    dialog = HistoryDialog(TranscriptHistoryStore(), settings_store)

    assert not archive.exists()
    dialog._open_recordings_button.click()
    settings_store.save(AppSettings(recordings_dir=str(replacement)))
    dialog._open_recordings_button.click()

    assert archive.is_dir()
    assert opened == [archive, replacement]
    _ = app


@pytest.mark.parametrize("raise_error", [False, True])
def test_open_recordings_folder_reports_file_manager_failure(
    monkeypatch, tmp_path, raise_error
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(recordings_dir=str(tmp_path)))
    shown = _record_message_boxes(monkeypatch)

    def open_directory(path):
        assert path == tmp_path
        if raise_error:
            raise OSError("File manager unavailable")
        return False

    monkeypatch.setattr(history_dialog, "open_directory", open_directory)
    dialog = HistoryDialog(TranscriptHistoryStore(), settings_store)

    dialog._open_recordings_button.click()

    [(title, message)] = shown
    assert title == "Recordings folder"
    assert str(tmp_path) in message
    assert "Settings > Audio" in message
    _ = app


def _answer_yes(monkeypatch) -> None:
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *_args, **_kwargs: QtWidgets.QMessageBox.Yes,
    )


def test_an_edit_is_refused_when_the_history_cannot_be_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """The edit is refused, and the transcript it would have replaced stays."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    monkeypatch.setattr(
        "stt_app.history_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: "alpha edited",
    )
    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog._search_edit.setText("alpha")
    dialog._table.selectRow(0)
    shown = _record_message_boxes(monkeypatch)

    with files_no_read_gets_past(history_store.path, backup_path(history_store.path)):
        dialog._edit_button.click()

    assert [title for title, _text in shown] == ["Edit failed"]
    assert "could not be read" in shown[0][1]
    assert "history.json" in shown[0][1]
    assert [entry.text for entry in history_store.load()] == ["alpha"]
    _ = app


def test_a_delete_is_refused_when_the_history_cannot_be_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """The confirmation was given, the entries are still there, and it says so.

    Without the guard the user confirms a deletion, nothing happens, and the
    list still shows both rows -- indistinguishable from a broken button.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha"), _entry("beta")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    _answer_yes(monkeypatch)
    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    dialog._table.selectRow(0)
    shown = _record_message_boxes(monkeypatch)

    with files_no_read_gets_past(history_store.path, backup_path(history_store.path)):
        dialog._delete_button.click()

    assert [title for title, _text in shown] == ["Delete failed"]
    assert "could not be read" in shown[0][1]
    assert history_store.count() == 2
    _ = app


@pytest.mark.parametrize("unreadable", [True, False])
@pytest.mark.parametrize("new_limit", [1, 30, 0])
def test_limit_changes_with_an_unavailable_history(
    monkeypatch, tmp_path, files_no_read_gets_past, unreadable, new_limit
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha"), _entry("beta"), _entry("gamma")])
    intact = history_store.path.read_bytes()
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    shown = _record_message_boxes(monkeypatch)
    if unreadable:
        locked_paths = (history_store.path, backup_path(history_store.path))
    else:
        history_store.path.write_text(
            json.dumps([json.loads(intact)[0], {"text": None}]), encoding="utf-8"
        )
        locked_paths = ()

    with files_no_read_gets_past(*locked_paths):
        dialog._max_items_spin.setValue(new_limit)

    if not unreadable:
        assert backup_path(history_store.path).read_bytes() == intact
        history_store.path.write_bytes(intact)
    saved_limit = settings_store.load().history_max_items
    assert history_store.add_entry(_entry("delta"), max_items=saved_limit)
    assert history_store.count() == 4
    expected_limit = 20 if new_limit == 1 else new_limit
    assert saved_limit == dialog._max_items_spin.value() == expected_limit
    if new_limit == 1:
        assert [title for title, _text in shown] == ["History limit unchanged"]
        reason = "could not be read" if unreadable else "partially damaged"
        assert reason in shown[0][1]
    else:
        assert shown == []
    _ = app


def test_an_import_is_refused_when_the_history_cannot_be_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """The import file is readable and the history is not, so nothing is written.

    This is the site where the old behaviour destroyed data rather than only
    misreporting: `append_entries` read the locked history as empty and wrote
    the imported entries over the intact file.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("old-1"), _entry("old-2")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    import_file = tmp_path / "import.json"
    import_file.write_text(
        json.dumps(
            [
                {
                    "created_at": "2026-03-03T00:00:00+00:00",
                    "text": "new-1",
                    "engine": "local",
                    "model": "small",
                    "mode": "batch",
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getOpenFileName",
        lambda *_args, **_kwargs: (str(import_file), "JSON files (*.json)"),
    )
    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    shown = _record_message_boxes(monkeypatch)

    with files_no_read_gets_past(history_store.path, backup_path(history_store.path)):
        dialog._import_history()

    assert [title for title, _text in shown] == ["Import failed"]
    assert "could not be read" in shown[0][1]
    assert [entry.text for entry in history_store.load()] == ["old-1", "old-2"]
    _ = app


@pytest.mark.parametrize("confirm", [False, True])
def test_clear_requests_consent_for_stale_backup_only(monkeypatch, tmp_path, confirm):
    history = TranscriptHistoryStore(path=tmp_path / "history.json")
    history.save([_entry("obsolete")])
    history.path.write_text("[]", encoding="utf-8")
    dialog = HistoryDialog(
        history_store=history, settings_store=SettingsStore(tmp_path / "settings.json")
    )
    prompts = []

    def answer(_parent, _title, text, *_args):
        prompts.append(text)
        return QtWidgets.QMessageBox.Yes if confirm else QtWidgets.QMessageBox.No

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", answer)
    _record_message_boxes(monkeypatch, kind="information")
    dialog._clear_button.click()
    assert len(prompts) == 1 and "backup" in prompts[0]
    assert history.load() == []
    assert (
        bool(json.loads(backup_path(history.path).read_text(encoding="utf-8")))
        is not confirm
    )


def test_a_clear_is_refused_while_only_the_primary_cannot_be_read(
    monkeypatch, tmp_path, files_no_read_gets_past
):
    """The count comes from the backup, so the flow reaches the write.

    `run_history_clear` asks `count()` first and returns early on 0, which is
    what a store with no readable copy answers -- but a locked primary beside a
    readable backup answers the backup's count, so the confirmation is shown
    and the clear is reached. Nothing may be deleted there: the store cannot
    read the file it would be deleting.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save([_entry("alpha"), _entry("beta")])
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    _answer_yes(monkeypatch)
    dialog = HistoryDialog(
        history_store=history_store,
        settings_store=settings_store,
    )
    shown = _record_message_boxes(monkeypatch)

    with files_no_read_gets_past(history_store.path):
        dialog._clear_button.click()

    assert [title for title, _text in shown] == ["Clear failed"]
    assert "could not be read" in shown[0][1]
    assert history_store.count() == 2
    assert not sorted(tmp_path.glob("*.corrupt.*"))
    _ = app


def test_an_empty_history_says_so_and_a_filled_one_does_not(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings())
    dialog = HistoryDialog(history_store=history_store, settings_store=settings_store)
    dialog.show()
    app.processEvents()

    notice = dialog._empty_notice._label
    assert notice.isVisible()
    assert notice.text().startswith("No transcripts yet.")
    viewport = dialog._table.viewport()
    assert notice.geometry().center().x() == pytest.approx(
        viewport.rect().center().x(), abs=2
    )

    history_store.save([_entry("alpha")])
    dialog.reload(force=True)
    app.processEvents()

    assert not notice.isVisible()
    # The pickers' names, not the stored ids.
    assert dialog._table.item(0, 1).text() == "Local"
    dialog.close()


def test_history_search_finds_full_text_and_keeps_actions_on_visible_entries(
    monkeypatch, tmp_path
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history = TranscriptHistoryStore(tmp_path / "history.json")
    target = _entry("Initial transcript. " * 300 + "Straße\nCafe\u0301")
    other = _entry("An unrelated dictation")
    other.created_at = target.created_at
    history.save([target, other])
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(AppSettings(history_max_items=1))
    dialog = HistoryDialog(history, settings)
    dialog.show()
    app.processEvents()
    assert dialog._table.rowCount() == 1
    assert dialog._detail.toPlainText() == other.text

    with monkeypatch.context() as patch:

        def unexpected_read(*_args, **_kwargs):
            pytest.fail("Typing should use the snapshot already loaded by History.")

        patch.setattr(history, "recent_entries_with_count", unexpected_read)
        dialog._search_edit.setText("  STRASSE  CAFÉ  ")

    assert dialog._table.rowCount() == 1
    assert "Straße" not in dialog._table.item(0, 3).text()
    assert dialog._history_count_label.text() == "1 match · 2 stored entries"
    assert not dialog._delete_button.isEnabled()
    dialog._table.selectRow(0)

    new_match = _entry("Straße Café, mentioned again")
    new_match.created_at = target.created_at
    history.save([target, other, new_match])
    dialog.reload(force=True)

    assert dialog._table.rowCount() == 2
    assert dialog._selected_entries() == [target]
    assert dialog._detail.toPlainText() == target.text

    clipboard = _FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", clipboard.setText)
    dialog._copy_button.click()
    assert clipboard.text() == target.text
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "question", lambda *args: QtWidgets.QMessageBox.Yes
    )
    dialog._delete_button.click()
    assert history.load() == [other, new_match]
    assert not dialog._delete_button.isEnabled()

    def cancel_clear(_parent, _title, text, *_args):
        assert "entire transcript history (2 entries)" in text
        return QtWidgets.QMessageBox.No

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", cancel_clear)
    dialog._clear_button.click()
    assert history.load() == [other, new_match]

    dialog._search_edit.setText("no such transcript")
    assert dialog._table.rowCount() == 0
    assert dialog._empty_notice._label.isVisible()
    assert "No matching transcripts" in dialog._empty_notice._label.text()
    clear_search = dialog._search_edit.findChild(QtWidgets.QToolButton)
    assert clear_search.isVisible()
    clear_search.click()
    assert dialog._table.rowCount() == 1
    assert dialog._detail.toPlainText() == new_match.text
    assert not dialog._empty_notice._label.isVisible()


def test_pressing_enter_in_history_search_does_not_open_the_recordings_folder(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history = TranscriptHistoryStore(tmp_path / "history.json")
    history.save([_entry("alpha")])
    dialog = HistoryDialog(history, SettingsStore(tmp_path / "settings.json"))
    dialog.show()
    app.processEvents()
    dialog._search_edit.setFocus()
    dialog._search_edit.setText("alpha")
    dialog._open_recordings_button.clicked.disconnect()
    clicked = QtTest.QSignalSpy(dialog._open_recordings_button.clicked)

    QtTest.QTest.keyClick(dialog._search_edit, QtCore.Qt.Key_Return)
    QtTest.QTest.keyClick(dialog._search_edit, QtCore.Qt.Key_Enter)

    assert clicked.count() == 0
    assert dialog._search_edit.text() == "alpha"
    assert dialog.isVisible()


def _long_entry(text: str, *, model: str = "small") -> TranscriptHistoryEntry:
    return TranscriptHistoryEntry.new(
        text=text, engine="custom", model=model, mode="batch"
    )


def _history_dialog(tmp_path, entries) -> HistoryDialog:
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    history_store = TranscriptHistoryStore(path=tmp_path / "history.json")
    history_store.save(entries)
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(history_max_items=20))
    return HistoryDialog(history_store=history_store, settings_store=settings_store)


def test_a_long_model_id_does_not_squeeze_the_text_column(tmp_path):
    long_id = "mistralai/voxtral-small-24b-2507-instruct-chat-template-q4_k_m"
    dialog = _history_dialog(tmp_path, [_long_entry("hallo welt", model=long_id)])
    dialog.show()
    QtWidgets.QApplication.processEvents()

    model_cell = dialog._table.item(0, 2)
    assert model_cell.text() != long_id
    assert len(model_cell.text()) <= 32
    assert model_cell.toolTip() == f"Custom endpoint / {long_id}"
    # The column is as wide as the capped label, not the whole id.
    metrics = dialog._table.fontMetrics()
    assert dialog._table.columnWidth(2) < metrics.horizontalAdvance(long_id)
    assert dialog._table.columnWidth(3) > dialog._table.columnWidth(2)


def test_a_reload_keeps_the_detail_pane_where_the_reader_scrolled_it(tmp_path):
    """Switching back to the window reloads the list and re-selects the same
    entry; the detail pane used to jump to the top, losing the reader's place
    in a long transcript."""
    text = "\n".join(f"line {number}" for number in range(400))
    dialog = _history_dialog(tmp_path, [_long_entry(text)])
    dialog.show()
    QtWidgets.QApplication.processEvents()
    bar = dialog._detail.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    scrolled = bar.value()

    dialog.reload(force=True)
    QtWidgets.QApplication.processEvents()

    assert dialog._detail.toPlainText() == text
    assert bar.value() == scrolled


def test_a_different_text_in_the_detail_pane_starts_at_the_top(tmp_path):
    long_text = "\n".join(f"line {number}" for number in range(400))
    dialog = _history_dialog(
        # Newest first: the long one is row 0 and selected at the start.
        tmp_path,
        [_long_entry("another transcript"), _long_entry(long_text)],
    )
    dialog.show()
    QtWidgets.QApplication.processEvents()
    bar = dialog._detail.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    assert bar.value() > 0

    dialog._table.selectRow(1)
    assert dialog._detail.toPlainText() == "another transcript"
    dialog._table.selectRow(0)

    assert dialog._detail.toPlainText() == long_text
    assert bar.value() == 0


def test_an_edit_of_one_of_two_identical_entries_is_refused_with_the_reason(
    monkeypatch, tmp_path
):
    """The edited text used to land on the first of the two rows whichever one
    was chosen. The store refuses, and the dialog shows its reason."""
    entry = _entry("alpha")
    dialog = _history_dialog(tmp_path, [entry, entry])
    monkeypatch.setattr(
        "stt_app.history_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: "alpha edited",
    )
    dialog._table.selectRow(1)
    shown = _record_message_boxes(monkeypatch)

    dialog._edit_button.click()

    assert [title for title, _text in shown] == ["Edit failed"]
    assert "identical copies" in shown[0][1]
    assert [e.text for e in dialog._history_store.load()] == ["alpha", "alpha"]


def _scrolled_halfway(dialog: HistoryDialog):
    dialog.show()
    QtWidgets.QApplication.processEvents()
    bar = dialog._detail.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    assert bar.value() > 0
    return bar, bar.value()


def test_editing_the_shown_entry_keeps_the_detail_scroll_position(
    monkeypatch, tmp_path
):
    """The pane decides by the entry, not by its text: the edited entry is the
    same entry, and editing it used to send the reader back to the top."""
    text = "\n".join(f"line {number}" for number in range(400))
    dialog = _history_dialog(tmp_path, [_long_entry(text)])
    bar, scrolled = _scrolled_halfway(dialog)
    monkeypatch.setattr(
        "stt_app.history_dialog.TranscriptEditDialog.get_text",
        lambda *_args, **_kwargs: text.replace("line 3\n", "line three\n"),
    )

    dialog._edit_button.click()
    QtWidgets.QApplication.processEvents()

    assert "line three" in dialog._detail.toPlainText()
    assert bar.value() == scrolled


def test_another_entry_with_the_same_text_starts_at_the_top(tmp_path):
    text = "\n".join(f"line {number}" for number in range(400))
    dialog = _history_dialog(tmp_path, [_long_entry(text), _long_entry(text)])
    bar, _scrolled = _scrolled_halfway(dialog)

    dialog._table.selectRow(1)

    assert dialog._detail.toPlainText() == text
    assert bar.value() == 0


def test_clear_rechecks_the_contents_even_at_a_full_limit(monkeypatch, tmp_path):
    history = TranscriptHistoryStore(path=tmp_path / "history.json")
    history.save([_entry("old")])
    dialog = HistoryDialog(
        history_store=history, settings_store=SettingsStore(tmp_path / "settings.json")
    )
    shown = _record_message_boxes(monkeypatch)

    def answer(*_args):
        history.add_entry(_entry("new"), max_items=1)
        return QtWidgets.QMessageBox.Yes

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", answer)
    dialog._clear_button.click()
    assert [entry.text for entry in history.load()] == ["new"]
    assert "History changed" in shown[0][1]
