"""What the user is told once a paste's read receipt is in.

A paste used to be "Done" the moment its keystroke went out. The owner's
report of 2026-11-24: the overlay says inserted, nothing arrived; and with
several results queued, the one that missed was no longer shown once the
next one had landed. The receipt (`clipboard_owner`) says whether any
program fetched the transcript; these tests settle it by hand and pin what
the user gets.
"""

from __future__ import annotations

import itertools
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import FakeTextInserter
from test_controller_paste_target_check import (
    FakePasteTargetCheck,
    _dictate,
    _make,
    _rows,
)

from stt_app.clipboard_owner import RECEIPT_READ, RECEIPT_UNKNOWN, RECEIPT_UNREAD
from stt_app.config import (
    CLIPBOARD_RESTORE_DELAY_S,
    GRANITE_CTC_MODEL_SIZE,
    NEMOTRON_MODEL_SIZE,
    OVERLAY_ERROR_ACTION_INSERT,
    OVERLAY_ERROR_ACTION_NONE,
    OVERLAY_WARNING_NOT_INSERTED,
    PARAKEET_MODEL_SIZE,
    PASTE_READ_RECEIPT_WAIT_S,
)
from stt_app.paste_target_check import VERDICT_NOT_TEXT_FIELD, VERDICT_TEXT_FIELD
from stt_app.settings_store import AppSettings
from stt_app.text_inserter import TextInsertionError, TextMayHaveBeenPastedError
from stt_app.transcript_history import TranscriptHistoryStore, edited_entry

EVIDENCE = "reason=test reader=- read_ms=- refused=0"


class ReceiptInserter(FakeTextInserter):
    """A fake inserter whose pastes carry a read receipt the test settles."""

    def __init__(self, fail_texts=()):
        super().__init__()
        self._ids = itertools.count(101)
        self._fail_texts = set(fail_texts)
        self.handler = None
        # The last paste's id while its receipt is to come.
        self.pending = None

    def set_paste_receipt_handler(self, handler):
        self.handler = handler

    def insert_text_with_options(
        self,
        text,
        target_hwnd=None,
        paste_mode="auto",
        restore_clipboard=True,
        **_kwargs,
    ):
        if text in self._fail_texts:
            self.calls.append((text, target_hwnd, paste_mode))
            raise TextInsertionError("failed insert")
        result = super().insert_text_with_options(
            text,
            target_hwnd=target_hwnd,
            paste_mode=paste_mode,
            restore_clipboard=restore_clipboard,
        )
        self.pending = next(self._ids)
        return result

    def pending_receipt_id(self):
        return self.pending

    def insert_with_uncertain_outcome(
        self, text, *, target_hwnd, paste_mode, **_kwargs
    ):
        self.calls.append((text, target_hwnd, paste_mode))
        raise TextMayHaveBeenPastedError("short send")

    def settle(self, app, transaction_id, verdict):
        """The inserter reports the paste's final receipt."""
        if self.pending == transaction_id:
            self.pending = None
        self.handler(transaction_id, verdict, EVIDENCE)
        # The controller takes it through a queued connection.
        app.processEvents()


def _make_with_receipts(monkeypatch, tmp_path, check=None, **kwargs):
    inserter = ReceiptInserter(fail_texts=kwargs.pop("fail_texts", ()))
    controller, app, overlay, _inserter, beeps = _make(
        monkeypatch, tmp_path, check, inserter=inserter, **kwargs
    )
    tray: list[str] = []
    controller.background_insertion_failed.connect(tray.append)
    return controller, app, overlay, inserter, beeps, tray


def test_a_paste_no_window_fetched_is_reported_as_not_inserted(monkeypatch, tmp_path):
    controller, app, overlay, inserter, beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    _dictate(controller, "hello world")
    assert overlay.states[-1] == ("Done", "hello world")
    assert _rows(overlay) == []

    inserter.settle(app, 101, RECEIPT_UNREAD)

    state, detail = overlay.states[-1]
    assert state == "Error"
    assert "no window took the text from the clipboard" in detail
    assert "press Insert" in detail and "hello world" in detail
    kwargs = overlay.state_kwargs[-1]
    assert kwargs["error_action"] == OVERLAY_ERROR_ACTION_INSERT
    assert kwargs["warning"] == OVERLAY_WARNING_NOT_INSERTED
    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not inserted")
    # The overlay carries a foreground paste's report; the tray stays quiet.
    assert tray == []
    assert beeps == [1], "no check ran, so the tone played with the paste"

    controller.insert_failed_text()

    assert [call[0] for call in inserter.calls] == ["hello world", "hello world"]
    assert _rows(overlay) == [], "the row of the inserted text stayed listed"
    controller.shutdown()


def test_a_fetched_paste_and_one_without_evidence_stay_done(monkeypatch, tmp_path):
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    for transaction_id, text, verdict in (
        (101, "first words", RECEIPT_READ),
        (102, "second words", RECEIPT_UNKNOWN),
    ):
        _dictate(controller, text)
        inserter.settle(app, transaction_id, verdict)
        assert overlay.states[-1] == ("Done", text)

    assert _rows(overlay) == [] and tray == []
    assert controller._paste_checks == {}
    controller.shutdown()


def test_a_fetched_transcript_never_overrules_the_caret(monkeypatch, tmp_path):
    """Edge and Chrome fetch the clipboard text on every Ctrl+V, with the
    focus on a button as on a text field (measured 2026-11-25): "read" says
    the keystroke reached the browser, nothing about the element."""
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, check
    )
    _dictate(controller, "hello world")
    check.answer(VERDICT_NOT_TEXT_FIELD)
    rows = _rows(overlay)
    shown = overlay.states[-1]

    inserter.settle(app, 101, RECEIPT_READ)

    assert len(rows) == 1 and _rows(overlay) == rows
    assert rows[0].startswith("Not in a text field")
    assert overlay.states[-1] == shown and shown[0] == "Error"
    assert beeps == []
    assert controller._paste_checks == {}
    controller.shutdown()


def test_a_doubtful_paste_no_window_fetched_becomes_a_failed_paste(
    monkeypatch, tmp_path
):
    """One row and one report: the caret's guess, then the evidence for it."""
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path, check
    )
    _dictate(controller, "hello world")
    check.answer(VERDICT_NOT_TEXT_FIELD)
    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not in a text field")
    shown = overlay.states[-1]

    inserter.settle(app, 101, RECEIPT_UNREAD)

    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not inserted")
    assert overlay.states[-1] == shown, "the report was painted a second time"
    assert tray == [] and beeps == []
    controller.shutdown()


def test_a_text_field_verdict_does_not_outweigh_an_unread_receipt(
    monkeypatch, tmp_path
):
    """The caret of 2026-10-26 and 2026-11-23 appeared; the text did not."""
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, check
    )
    _dictate(controller, "hello world")
    check.answer(VERDICT_TEXT_FIELD)
    assert overlay.states[-1] == ("Done", "hello world") and beeps == [1]

    inserter.settle(app, 101, RECEIPT_UNREAD)

    assert overlay.states[-1][0] == "Error"
    assert len(_rows(overlay)) == 1
    controller.shutdown()


@pytest.mark.parametrize("before_next_paste", [True, False], ids=["early", "late"])
@pytest.mark.parametrize("history_outcome", ["saved", "unsaved", "trimmed", "deleted"])
def test_superseded_doubtful_paste_stays_recoverable_without_history(
    monkeypatch, tmp_path, history_outcome, before_next_paste
):
    check = FakePasteTargetCheck()
    controller, _app, overlay, inserter, _beeps = _make(monkeypatch, tmp_path, check)
    controller.settings.keep_transcript_in_clipboard = True
    messages = []
    controller.background_insertion_failed.connect(messages.append)
    original_add = TranscriptHistoryStore.add_entry
    first, second = "first transcript", "second transcript"

    def add_entry(store, entry, *args, **kwargs):
        if history_outcome == "unsaved" and entry.text == first:
            return False
        return original_add(store, entry, *args, **kwargs)

    monkeypatch.setattr(TranscriptHistoryStore, "add_entry", add_entry)
    if history_outcome in {"trimmed", "deleted"}:
        monkeypatch.setattr(controller, "_committed_history_limit", lambda: 1)
    try:
        _dictate(controller, first)
        if before_next_paste:
            # With another screen visible, the caret verdict reports via tray.
            controller.show_overlay_notice("Status changed.")
            check.answer(VERDICT_NOT_TEXT_FIELD)
            assert len(_rows(overlay)) == 1
        if history_outcome == "deleted":
            first_entry = controller._last_history_entry
            assert controller._history_store.delete_entry(first_entry) == 1
        _dictate(controller, second)
        if history_outcome != "saved":
            assert [entry.text for entry in controller._history_store.load()] == [
                second
            ]
        if not before_next_paste:
            check.answer(VERDICT_NOT_TEXT_FIELD)
        check.answer(VERDICT_TEXT_FIELD)

        assert [call[0] for call in inserter.calls] == [first, second]
        assert inserter.restore_flags == [False, False]
        assert overlay.states[-1] == ("Done", second)
        recoverable = history_outcome in {"unsaved", "trimmed"}
        assert [row.text for row in controller._repaste_rows()] == (
            [first] if recoverable else []
        )
        (message,) = messages
        if history_outcome != "deleted":
            reported_saved = history_outcome == "saved" or (
                history_outcome == "trimmed" and before_next_paste
            )
            assert ("the text is saved in history" in message) is reported_saved
        if recoverable:
            controller.repaste_last_transcript()
            assert [call[0] for call in inserter.calls] == [first, second, first]
            assert _rows(overlay) == []
    finally:
        controller.shutdown()


@pytest.mark.parametrize("before_import", [True, False], ids=["early", "late"])
def test_import_worker_retention_keeps_doubtful_paste_recoverable(
    monkeypatch, tmp_path, before_import
):
    check = FakePasteTargetCheck()
    controller, _app, _overlay, inserter, _beeps = _make(monkeypatch, tmp_path, check)
    monkeypatch.setattr(controller, "_committed_history_limit", lambda: 1)
    try:
        _dictate(controller, "first transcript")
        if before_import:
            check.answer(VERDICT_NOT_TEXT_FIELD)
        with ThreadPoolExecutor(max_workers=1) as worker:
            appended = worker.submit(
                controller._append_transcript_history,
                "imported transcript",
                controller.settings,
                "import",
                source_recording_id="",
            )
            assert appended.result(timeout=5) is not None
        assert [row.text for row in controller._history_store.load()] == [
            "imported transcript"
        ]

        # A new paste can be handled before the queued Qt notification runs.
        _dictate(controller, "new transcript")
        if not before_import:
            check.answer(VERDICT_NOT_TEXT_FIELD)
        check.answer(VERDICT_TEXT_FIELD)

        assert [call[0] for call in inserter.calls] == [
            "first transcript",
            "new transcript",
        ]
        (row,) = controller._repaste_rows()
        assert row.text == "first transcript"
        assert not row.saved_in_history
    finally:
        controller.shutdown()


def test_worker_trim_between_history_commit_and_return_invalidates_new_result(
    monkeypatch, tmp_path
):
    check = FakePasteTargetCheck()
    controller, _app, _overlay, _inserter, _beeps = _make(monkeypatch, tmp_path, check)
    monkeypatch.setattr(controller, "_committed_history_limit", lambda: 1)
    original_add = controller._history_store.add_entry

    def append_with_import(entry, limit):
        saved = original_add(entry, limit)
        if entry.text == "first":
            with ThreadPoolExecutor(max_workers=1) as worker:
                append = worker.submit(
                    controller._append_transcript_history,
                    "imported",
                    controller.settings,
                    "import",
                    source_recording_id="",
                )
                assert append.result(timeout=5) is not None
        return saved

    monkeypatch.setattr(controller._history_store, "add_entry", append_with_import)
    try:
        _dictate(controller, "first")
        assert [row.text for row in controller._history_store.load()] == ["imported"]
        _dictate(controller, "second")
        check.answer(VERDICT_NOT_TEXT_FIELD)
        check.answer(VERDICT_TEXT_FIELD)
        (row,) = controller._repaste_rows()
        assert row.text == "first"
        assert not row.saved_in_history
    finally:
        controller.shutdown()


@pytest.mark.parametrize("source", ["partial", "deferred"])
def test_worker_trim_before_quit_warns_about_missing_history(
    monkeypatch, tmp_path, source
):
    check = FakePasteTargetCheck()
    controller, _app, _overlay, inserter, _beeps = _make(monkeypatch, tmp_path, check)
    monkeypatch.setattr(controller, "_committed_history_limit", lambda: 1)
    try:
        if source == "partial":
            entry = controller._append_transcript_history(
                "first", controller.settings, "streaming", source_recording_id=""
            )
            controller._set_last_transcript(
                "first", entry, is_rescued_stream_partial=True
            )
        else:
            controller.start_recording()
            controller.stop_recording()
            first_token = controller._active_request_token
            controller.start_recording()
            controller._on_transcription_ready("first", request_token=first_token)
        assert [row.text for row in controller._history_store.load()] == ["first"]
        assert not controller.quit_pending_work().has_unsaved_transcripts
        with ThreadPoolExecutor(max_workers=1) as worker:
            append = worker.submit(
                controller._append_transcript_history,
                "imported",
                controller.settings,
                "import",
                source_recording_id="",
            )
            assert append.result(timeout=5) is not None
        assert [row.text for row in controller._history_store.load()] == ["imported"]
        # Quit can run ahead of the signal queued by the import worker.
        work = controller.quit_pending_work()
        assert work.asks_before_quit and work.has_unsaved_transcripts
        assert not inserter.calls
    finally:
        controller.shutdown()


def test_retention_reaches_deferred_history_before_the_joined_paste(
    monkeypatch, tmp_path
):
    check = FakePasteTargetCheck()
    controller, _app, _overlay, inserter, _beeps = _make(monkeypatch, tmp_path, check)
    monkeypatch.setattr(controller, "_committed_history_limit", lambda: 1)
    try:
        controller.start_recording()
        controller.stop_recording()
        first_token = controller._active_request_token
        controller.start_recording()
        controller.stop_recording()
        controller._on_transcription_ready("first", request_token=first_token)
        assert not inserter.calls
        assert [row.text for row in controller._history_store.load()] == ["first"]

        controller._on_transcription_ready(
            "second", request_token=controller._active_request_token
        )
        assert [call[0] for call in inserter.calls] == ["first second"]
        assert [row.text for row in controller._history_store.load()] == ["second"]
        check.answer(VERDICT_NOT_TEXT_FIELD)

        (row,) = controller._repaste_rows()
        assert row.text == "first second"
        assert row.parts[0] == (None, "first")
        assert not row.saved_in_history
    finally:
        controller.shutdown()


def _queue_two(controller, first, second):
    """Two results pasted in the background, each during the next recording."""
    controller.start_recording()
    controller.stop_recording()
    token_a = controller._active_request_token
    controller.start_recording()
    controller._on_transcription_ready(first, request_token=token_a)
    controller.stop_recording()
    token_b = controller._active_request_token
    controller.start_recording()
    controller._on_transcription_ready(second, request_token=token_b)


def test_a_queued_paste_that_missed_stays_listed_after_the_next_one_landed(
    monkeypatch, tmp_path
):
    """The owner's second symptom. In 0.13.0 the next paste dropped the
    doubtful row of the one that missed, and nothing showed it any more. B
    was being recorded when A's paste went out, so its paste supersedes
    nothing, and the receipt turns the doubtful row into the failed one."""
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path, check, immediate_insert=True
    )
    _queue_two(controller, "transcript A", "transcript B")
    check.answer(VERDICT_NOT_TEXT_FIELD)
    assert [call[0] for call in inserter.calls] == ["transcript A", "transcript B"]
    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not in a text field")
    assert len(tray) == 1 and "does not look like a text field" in tray[0]
    tray.clear()

    # The second paste replaced A's transcript on the clipboard, unfetched.
    inserter.settle(app, 101, RECEIPT_UNREAD)

    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not inserted")
    assert '"transcript A"' in rows[0]
    # The user has this paste's report already.
    assert tray == []
    # The live recording keeps the overlay.
    assert overlay.states[-1][0] == "Listening"

    check.answer(VERDICT_TEXT_FIELD)
    inserter.settle(app, 102, RECEIPT_READ)
    controller.stop_recording()
    controller._on_transcription_ready(
        "transcript C", request_token=controller._active_request_token
    )

    assert len(_rows(overlay)) == 1, "a later paste dropped the failed row"
    controller.shutdown()


@pytest.mark.parametrize("receipt", [RECEIPT_READ, RECEIPT_UNREAD])
def test_a_paced_f10_supersedes_the_doubtful_overlay_insert(
    monkeypatch, tmp_path, receipt
):
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, check, fail_texts=("definitely missing",)
    )
    wait_s = 0.0
    monkeypatch.setattr(controller, "_paste_pace_wait_s", lambda: wait_s)
    try:
        _dictate(controller, "definitely missing")
        inserter._fail_texts.clear()
        _dictate(controller, "doubtful words")
        check.answer(VERDICT_NOT_TEXT_FIELD)
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

        wait_s = CLIPBOARD_RESTORE_DELAY_S
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [
            "definitely missing",
            "doubtful words",
        ]
        wait_s = 0.0
        controller._on_paste_pace_timeout()
        assert [call[0] for call in inserter.calls] == [
            "definitely missing",
            "doubtful words",
            "definitely missing",
        ]
        assert _rows(overlay) == []
        assert overlay.states[-1] == ("Done", "definitely missing")
        assert (
            overlay.state_kwargs[-1].get("error_action") != OVERLAY_ERROR_ACTION_INSERT
        )

        # Supersession retires the offer, but an unread receipt is still
        # evidence that this transcript actually missed its window.
        inserter.settle(app, 101, receipt)
        rows = _rows(overlay)
        if receipt == RECEIPT_UNREAD:
            assert len(rows) == 1 and rows[0].startswith("Not inserted")
            assert '"doubtful words"' in rows[0]
        else:
            assert rows == []
    finally:
        controller.shutdown()


@pytest.mark.parametrize("retry_receipt", [RECEIPT_READ, RECEIPT_UNREAD])
def test_joined_f10_retires_old_receipts_for_the_rows_it_retries(
    monkeypatch, tmp_path, retry_receipt
):
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, check, immediate_insert=True
    )
    try:
        _queue_two(controller, "first", "second")
        check.answer(VERDICT_NOT_TEXT_FIELD)
        check.answer(VERDICT_NOT_TEXT_FIELD)
        inserter.settle(app, 101, RECEIPT_READ)
        assert len(_rows(overlay)) == 2
        assert all(row.startswith("Not in a text field") for row in _rows(overlay))

        wait_s = PASTE_READ_RECEIPT_WAIT_S
        monkeypatch.setattr(controller, "_paste_pace_wait_s", lambda: wait_s)
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == ["first", "second"]

        send = inserter.insert_text_with_options

        def send_with_inherited_receipt(text, **kwargs):
            old_id = inserter.pending
            result = send(text, **kwargs)
            assert old_id == 102
            # The new paste replaces the old clipboard announcement. The
            # inserter reports its receipt inside the call, and the Qt slot
            # applies it after the re-paste has retired both rows.
            inserter.handler(old_id, RECEIPT_UNREAD, EVIDENCE)
            return result

        monkeypatch.setattr(
            inserter, "insert_text_with_options", send_with_inherited_receipt
        )
        wait_s = 0.0
        controller._on_paste_pace_timeout()
        assert [call[0] for call in inserter.calls] == [
            "first",
            "second",
            "first second",
        ]
        assert _rows(overlay) == []
        app.processEvents()
        assert _rows(overlay) == []

        inserter.settle(app, 103, retry_receipt)
        assert [row.text for row in controller._insertable_undelivered()] == (
            ["first second"] if retry_receipt == RECEIPT_UNREAD else []
        )
    finally:
        controller.shutdown()


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("has_history", [False, True])
def test_uncertain_whole_f10_blocks_only_its_own_result(
    monkeypatch, tmp_path, background, has_history
):
    if not has_history:
        monkeypatch.setattr(
            TranscriptHistoryStore, "add_entry", lambda *_args, **_kwargs: False
        )
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, immediate_insert=background
    )
    text = "same words"
    send = inserter.insert_text_with_options

    try:
        _dictate(controller, text)
        if background:
            controller.start_recording()
            controller.stop_recording()
            token = controller._active_request_token
            controller.start_recording()
            controller._on_transcription_ready(text, request_token=token)
            controller.cancel_current_action()
            assert controller._delivered_after_shown is not None
        attempts = len(inserter.calls)
        monkeypatch.setattr(
            inserter, "insert_text_with_options", inserter.insert_with_uncertain_outcome
        )
        controller.repaste_last_transcript()
        assert len(inserter.calls) == attempts + 1
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE
        overlay.set_state("Idle", "")
        controller.on_overlay_detail_cleared(text)

        monkeypatch.setattr(inserter, "insert_text_with_options", send)
        controller.repaste_last_transcript()
        assert len(inserter.calls) == attempts + 1
        assert "may already have been inserted" in overlay.detail

        # The old receipt describes the first send, before the uncertain
        # repeat. It must not offer another paste of the same result.
        inserter.settle(app, 102 if background else 101, RECEIPT_UNREAD)
        assert _rows(overlay) == []
        controller.repaste_last_transcript()
        assert len(inserter.calls) == attempts + 1

        if background:
            # The shown transcript has identical words and is a different
            # dictation. Its fallback must not inherit the background guard.
            controller._repaste_last_unless_possibly_inserted()
            assert len(inserter.calls) == attempts + 2
        else:
            _dictate(controller, text)
            controller.repaste_last_transcript()
            assert len(inserter.calls) == attempts + 3
    finally:
        controller.shutdown()


def test_uncertain_held_f10_leaves_a_new_identical_result_available(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        TranscriptHistoryStore, "add_entry", lambda *_args, **_kwargs: False
    )
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    text = "same words"
    send = inserter.insert_text_with_options
    wait_s = 0.0
    monkeypatch.setattr(
        inserter, "paste_pace_remaining_s", lambda: wait_s, raising=False
    )

    try:
        _dictate(controller, text)
        wait_s = CLIPBOARD_RESTORE_DELAY_S
        controller.repaste_last_transcript()
        assert len(inserter.calls) == 1
        wait_s = 0.0
        _dictate(controller, text)
        monkeypatch.setattr(
            inserter, "insert_text_with_options", inserter.insert_with_uncertain_outcome
        )
        controller._on_paste_pace_timeout()
        assert len(inserter.calls) == 3
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE

        inserter.settle(app, 101, RECEIPT_UNREAD)
        assert _rows(overlay) == []
        monkeypatch.setattr(inserter, "insert_text_with_options", send)
        controller.repaste_last_transcript()
        assert len(inserter.calls) == 4
    finally:
        controller.shutdown()


def test_uncertain_insert_of_a_rowless_f10_offer_blocks_f10(monkeypatch, tmp_path):
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    text = "ordinary transcript"
    send = inserter.insert_text_with_options

    try:
        _dictate(controller, text)
        inserter.settle(app, 101, RECEIPT_READ)
        inserter._fail_texts.add(text)
        controller.repaste_last_transcript()
        assert _rows(overlay) == []
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

        monkeypatch.setattr(
            inserter, "insert_text_with_options", inserter.insert_with_uncertain_outcome
        )
        controller.insert_failed_text()
        assert len(inserter.calls) == 3
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_NONE

        inserter._fail_texts.clear()
        monkeypatch.setattr(inserter, "insert_text_with_options", send)
        controller.repaste_last_transcript()
        assert len(inserter.calls) == 3
    finally:
        controller.shutdown()


@pytest.mark.parametrize("action", ["insert", "f10", "held_insert", "dismiss", "clear"])
def test_late_unread_receipt_joins_the_refused_f10_offer(monkeypatch, tmp_path, action):
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    text = "ordinary transcript"
    wait_s = 0.0
    monkeypatch.setattr(controller, "_paste_pace_wait_s", lambda: wait_s)
    try:
        _dictate(controller, text)
        wait_s = PASTE_READ_RECEIPT_WAIT_S
        controller.repaste_last_transcript()
        assert len(inserter.calls) == 1
        # The F10 timer can run before the deferred restore reports the
        # original paste. This repeat fails before sending a keystroke.
        inserter._fail_texts.add(text)
        wait_s = 0.0
        controller._on_paste_pace_timeout()
        assert len(inserter.calls) == 2
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

        if action in {"held_insert", "dismiss", "clear"}:
            wait_s = PASTE_READ_RECEIPT_WAIT_S
            controller.insert_failed_text()
        inserter.settle(app, 101, RECEIPT_UNREAD)
        (row,) = controller._insertable_undelivered()
        inserter._fail_texts.clear()

        if action == "insert":
            controller.insert_failed_text()
        elif action == "f10":
            controller.repaste_last_transcript()
        else:
            if action == "dismiss":
                controller.cancel_queued_transcription(row.row_id)
            elif action == "clear":
                overlay.set_state("Idle", "")
                controller.on_overlay_detail_cleared(text)
            wait_s = 0.0
            controller._on_paste_pace_timeout()

        assert [call[0] for call in inserter.calls] == [text] * (
            2 if action in {"dismiss", "clear"} else 3
        )
        assert controller._insertable_undelivered() == (
            [row] if action == "clear" else []
        )
        assert (
            overlay.state_kwargs[-1].get("error_action") != OVERLAY_ERROR_ACTION_INSERT
        )
    finally:
        controller.shutdown()


def test_an_unrelated_equal_receipt_keeps_its_row_separate_from_a_refused_f10_offer(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        TranscriptHistoryStore, "add_entry", lambda *_args, **_kwargs: False
    )
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    text = "same words"
    try:
        _dictate(controller, text)
        _dictate(controller, text)
        inserter._fail_texts.add(text)
        controller.repaste_last_transcript()
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

        inserter.settle(app, 101, RECEIPT_UNREAD)
        (row,) = controller._insertable_undelivered()
        inserter._fail_texts.clear()
        controller.insert_failed_text()

        assert len(inserter.calls) == 4
        assert controller._insertable_undelivered() == [row]
    finally:
        controller.shutdown()


def test_f10_of_equal_transcript_without_history_keeps_the_other_receipt(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        TranscriptHistoryStore, "add_entry", lambda *_args, **_kwargs: False
    )
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    text = "same words"
    try:
        _dictate(controller, text)
        _dictate(controller, text)
        assert controller._last_history_entry is None
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [text] * 3

        # F10 repeated the second result. Only the first is still missing.
        inserter.settle(app, 101, RECEIPT_UNREAD)
        (row,) = controller._insertable_undelivered()
        assert row.text == text and row.history_entry is None
        inserter.settle(app, 102, RECEIPT_UNREAD)
        inserter.settle(app, 103, RECEIPT_READ)
        assert controller._insertable_undelivered() == [row]
        assert overlay.state == "Done"
        assert sum("no window took the text" in message for message in tray) == 1
        assert not any("saved in history" in message for message in tray)
    finally:
        controller.shutdown()


@pytest.mark.parametrize(
    ("action", "receipt_before_retry"),
    [("insert", True), ("insert", False), ("f10", False)],
    ids=["insert-after-receipt", "insert-before-receipt", "f10-before-receipt"],
)
def test_edited_joined_receipt_updates_the_refused_f10_offer(
    monkeypatch, tmp_path, action, receipt_before_retry
):
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, fail_texts=("first", "second")
    )
    try:
        _dictate(controller, "first")
        _dictate(controller, "second")
        inserter._fail_texts.clear()
        controller.repaste_last_transcript()
        assert not controller._insertable_undelivered()

        inserter._fail_texts.add("first second")
        controller.repaste_last_transcript()
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

        original = next(
            row for row in controller._history_store.load() if row.text == "first"
        )
        assert controller._history_store.update_entry_text(original, "corrected") == 1
        controller.on_history_entry_edited(
            original, edited_entry(original, "corrected")
        )
        if receipt_before_retry:
            inserter.settle(app, 101, RECEIPT_UNREAD)
            assert [row.text for row in controller._insertable_undelivered()] == [
                "corrected second"
            ]
        offered = overlay.copy_text
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

        inserter._fail_texts.clear()
        if action == "insert":
            controller.insert_failed_text()
        else:
            controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [
            "first",
            "second",
            "first second",
            "first second",
            "corrected second",
        ]
        assert offered == "corrected second"
        if not receipt_before_retry:
            inserter.settle(app, 101, RECEIPT_UNREAD)
        assert not controller._insertable_undelivered()
        assert not controller._insert_action_text
    finally:
        controller.shutdown()


@pytest.mark.parametrize("doubtful", [False, True])
def test_uncertain_recovery_row_blocks_its_background_fallback(
    monkeypatch, tmp_path, doubtful
):
    check = FakePasteTargetCheck() if doubtful else None
    controller, app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, check, immediate_insert=True
    )
    text = "background transcript"
    send = inserter.insert_text_with_options
    try:
        controller.start_recording()
        controller.stop_recording()
        completed = controller._active_request_token
        controller.start_recording()
        controller._on_transcription_ready(text, request_token=completed)
        assert overlay.state == "Listening"
        if doubtful:
            check.answer(VERDICT_NOT_TEXT_FIELD)
        else:
            inserter.settle(app, 101, RECEIPT_UNREAD)
        assert [row.text for row in controller._insertable_undelivered()] == [text]

        monkeypatch.setattr(
            inserter, "insert_text_with_options", inserter.insert_with_uncertain_outcome
        )
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [text, text]
        assert not controller._insertable_undelivered()
        if doubtful:
            inserter.settle(app, 101, RECEIPT_UNREAD)
        monkeypatch.setattr(inserter, "insert_text_with_options", send)
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [text, text]

        # The guard must stay with this dictation, even when a later one
        # has exactly the same words.
        controller.cancel_current_action()
        _dictate(controller, text)
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [text, text, text, text]
    finally:
        controller.shutdown()


@pytest.mark.parametrize("dismiss", [False, True])
def test_a_joined_result_receipt_updates_an_already_held_f10(
    monkeypatch, tmp_path, dismiss
):
    controller, app, _overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, immediate_insert=True, fail_texts=("first", "second")
    )
    try:
        _queue_two(controller, "first", "second")
        controller.cancel_current_action()
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [
            "first",
            "second",
            "first second",
        ]
        assert not controller._insertable_undelivered()

        wait_s = PASTE_READ_RECEIPT_WAIT_S
        monkeypatch.setattr(controller, "_paste_pace_wait_s", lambda: wait_s)
        controller.repaste_last_transcript()
        # The restore can settle before the Qt timer dispatches the repeat.
        inserter.settle(app, 101, RECEIPT_UNREAD)
        (row,) = controller._insertable_undelivered()
        if dismiss:
            controller.cancel_queued_transcription(row.row_id)
        wait_s = 0.0
        controller._on_paste_pace_timeout()

        expected = ["first", "second", "first second"]
        if not dismiss:
            expected.append("first second")
        assert [call[0] for call in inserter.calls] == expected
        assert not controller._insertable_undelivered()
    finally:
        controller.shutdown()


def test_uncertain_joined_retry_blocks_its_latest_background_fallback(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, immediate_insert=True
    )
    send = inserter.insert_text_with_options
    try:
        _queue_two(controller, "first", "second")
        inserter.settle(app, 101, RECEIPT_UNREAD)
        inserter.settle(app, 102, RECEIPT_UNREAD)
        assert [row.text for row in controller._insertable_undelivered()] == [
            "first",
            "second",
        ]

        monkeypatch.setattr(
            inserter, "insert_text_with_options", inserter.insert_with_uncertain_outcome
        )
        controller.repaste_last_transcript()
        monkeypatch.setattr(inserter, "insert_text_with_options", send)
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [
            "first",
            "second",
            "first second",
        ]
    finally:
        controller.shutdown()


def test_a_queued_paste_no_window_fetched_is_reported_although_its_caret_looked_right(
    monkeypatch, tmp_path
):
    """The receipt alone: the target check saw a text field, the next paste
    went out, and A's transcript left the clipboard unfetched."""
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path, check, immediate_insert=True
    )
    _queue_two(controller, "transcript A", "transcript B")
    check.answer(VERDICT_TEXT_FIELD)
    assert _rows(overlay) == []
    tray.clear()

    inserter.settle(app, 101, RECEIPT_UNREAD)

    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not inserted")
    assert '"transcript A"' in rows[0]
    assert len(tray) == 1
    assert "no window took the text from the clipboard" in tray[0]
    assert "1 transcript is waiting to be inserted" in tray[0]
    controller.shutdown()


def test_a_queued_paste_that_failed_stays_listed_after_the_next_one_landed(
    monkeypatch, tmp_path
):
    """The half of the second symptom 0.13.0 already had right: a paste that
    raised is a row until it is inserted or dismissed."""
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path, immediate_insert=True, fail_texts={"transcript A"}
    )
    _queue_two(controller, "transcript A", "transcript B")

    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not inserted")
    assert '"transcript A"' in rows[0]
    assert len(tray) == 1 and "could not be inserted" in tray[0]
    assert inserter.calls[-1][0] == "transcript B"

    inserter.settle(app, 101, RECEIPT_READ)
    assert len(_rows(overlay)) == 1
    controller.shutdown()


def test_a_re_paste_of_the_same_text_makes_the_earlier_receipt_moot(
    monkeypatch, tmp_path, caplog
):
    """Nothing arrived, the user pressed the re-paste hotkey before the
    receipt was in: the first paste's "unread" must not list as missing a
    text they have just pasted again."""
    caplog.set_level(logging.INFO, logger="test.controller.paste_target_check")
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    _dictate(controller, "hello world")

    controller.repaste_last_transcript()
    inserter.settle(app, 101, RECEIPT_UNREAD)

    assert [call[0] for call in inserter.calls] == ["hello world", "hello world"]
    assert _rows(overlay) == [] and tray == []
    assert "dropped=repeated" in caplog.text

    inserter.settle(app, 102, RECEIPT_UNREAD)

    assert len(_rows(overlay)) == 1, "the re-paste's own receipt was dropped too"
    controller.shutdown()


def test_a_receipt_nobody_registered_changes_nothing(monkeypatch, tmp_path):
    """Streaming inserts report theirs as well."""
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    _dictate(controller, "hello world")

    inserter.settle(app, 999, RECEIPT_UNREAD)

    assert overlay.states[-1] == ("Done", "hello world")
    assert _rows(overlay) == [] and tray == []
    controller.shutdown()


def test_an_unread_receipt_never_paints_over_a_newer_screen(monkeypatch, tmp_path):
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    _dictate(controller, "hello world")
    controller.start_recording()

    inserter.settle(app, 101, RECEIPT_UNREAD)

    assert overlay.states[-1][0] == "Listening"
    assert len(_rows(overlay)) == 1
    assert len(tray) == 1 and "saved in history" in tray[0]
    controller.shutdown()


def test_a_receipt_after_shutdown_is_ignored(monkeypatch, tmp_path):
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path
    )
    _dictate(controller, "hello world")
    controller.shutdown()
    states = list(overlay.states)

    inserter.settle(app, 101, RECEIPT_UNREAD)

    assert overlay.states == states and tray == []


def test_a_paste_waiting_only_for_its_receipt_does_not_hold_a_quit(
    monkeypatch, tmp_path
):
    """The pace covers the wait; a quit must not hang on a receipt that a
    starved timer never reports."""
    check = FakePasteTargetCheck()
    controller, _app, _overlay, _inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, check
    )
    _dictate(controller, "hello world")
    assert controller.quit_pending_work().paste_settling is True

    check.answer(VERDICT_TEXT_FIELD)

    assert len(controller._paste_checks) == 1
    assert controller.quit_pending_work().paste_settling is False
    controller.shutdown()


def test_the_same_words_dictated_twice_keep_the_first_ones_receipt(
    monkeypatch, tmp_path
):
    """Two dictations of "okay." are two pastes. The second is no re-paste of
    the first, whose miss must still be reported."""
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, _beeps, tray = _make_with_receipts(
        monkeypatch, tmp_path, check
    )
    _dictate(controller, "okay.")
    check.answer(VERDICT_TEXT_FIELD)
    _dictate(controller, "okay.")

    latest = controller._last_history_entry
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert (overlay.state, overlay.detail) == ("Done", "okay.")
    assert controller._last_history_entry == latest
    assert not controller._insert_action_text
    assert tray

    rows = _rows(overlay)
    assert len(rows) == 1 and rows[0].startswith("Not inserted")
    controller.shutdown()


class _GatedInserter(ReceiptInserter):
    def __init__(self):
        super().__init__()
        self.offer_gate = None

    def set_offer_gate(self, gate):
        self.offer_gate = gate


@pytest.mark.parametrize(
    ("engine", "model_size", "announced_while_leased"),
    [
        ("local", PARAKEET_MODEL_SIZE, False),
        ("local", GRANITE_CTC_MODEL_SIZE, False),
        ("local", NEMOTRON_MODEL_SIZE, False),
        # faster-whisper kept the interpreter for 62 ms at most, the Node
        # runner is another process and a remote engine waits on a socket.
        ("local", "tiny", True),
        ("local", "cohere-transcribe-03-2026", True),
        ("groq", "tiny", True),
    ],
)
def test_no_paste_is_announced_while_an_in_process_onnx_runtime_is_in_use(
    monkeypatch, tmp_path, engine, model_size, announced_while_leased
):
    """Creating an ONNX session in this process kept the interpreter lock for
    1.0-1.9 s (measured 2026-11-25): a program fetching an announced
    transcript would wait that long for the owner window's Python callback.
    The controller's leases say when a preload, a job or a stream may do it."""
    inserter = _GatedInserter()
    controller, app, _overlay, _inserter, _beeps = _make(
        monkeypatch, tmp_path, FakePasteTargetCheck(), inserter=inserter
    )
    assert inserter.offer_gate() is True
    settings = AppSettings(engine=engine, model_size=model_size)

    lease = controller._acquire_transcriber_runtime(settings)

    assert inserter.offer_gate() is announced_while_leased
    lease.release()
    lease.release()
    assert inserter.offer_gate() is True
    controller.shutdown()
    _ = app


def test_a_loaded_onnx_model_no_longer_blocks_the_announcement(monkeypatch, tmp_path):
    """Parakeet and Granite CTC run their graphs without the lock (10 ms and
    4 ms measured): once the model is loaded, a job that decodes while an
    earlier result is pasted costs that paste nothing. Nemotron's decoding
    kept the lock for up to 0.8 s."""
    inserter = _GatedInserter()
    controller, app, _overlay, _inserter, _beeps = _make(
        monkeypatch, tmp_path, FakePasteTargetCheck(), inserter=inserter
    )
    parakeet = AppSettings(engine="local", model_size=PARAKEET_MODEL_SIZE)
    lease = controller._acquire_transcriber_runtime(parakeet)
    assert inserter.offer_gate() is False

    lease.transcriber.is_model_loaded = lambda: True

    assert inserter.offer_gate() is True
    lease.release()
    nemotron = AppSettings(engine="local", model_size=NEMOTRON_MODEL_SIZE)
    lease = controller._acquire_transcriber_runtime(nemotron)
    lease.transcriber.is_model_loaded = lambda: True
    assert inserter.offer_gate() is False
    lease.release()
    controller.shutdown()
    _ = app


def test_two_leases_of_an_onnx_runtime_both_have_to_end(monkeypatch, tmp_path):
    """A stream and an overlapping batch job: the second gets a runtime of
    its own, and the paste stays plain until both are released."""
    inserter = _GatedInserter()
    controller, app, _overlay, _inserter, _beeps = _make(
        monkeypatch, tmp_path, FakePasteTargetCheck(), inserter=inserter
    )
    settings = AppSettings(engine="local", model_size=NEMOTRON_MODEL_SIZE)

    shared = controller._acquire_transcriber_runtime(settings)
    isolated = controller._acquire_transcriber_runtime(settings)
    shared.release()

    assert inserter.offer_gate() is False
    isolated.release()
    assert inserter.offer_gate() is True
    controller.shutdown()
    _ = app


def _waiting_stream_tail(monkeypatch, tmp_path, check=None, *, committed="first"):
    controller, app, overlay, inserter, _, tray = _make_with_receipts(
        monkeypatch, tmp_path, check
    )
    wait = [3.0]
    monkeypatch.setattr(
        inserter, "paste_pace_remaining_s", lambda: wait[0], raising=False
    )
    controller._streaming_recording = True
    controller._active_session_mode = "streaming"
    controller._stream_text_state.committed_text = committed
    controller._stream_insert_ambiguous = True
    controller._target_window_handle, controller._target_focus_signature = (
        controller._current_insert_target()
    )
    controller._active_request_token = 1
    controller._register_transcription_job(
        1, controller.settings, "streaming", source_recording_id=""
    )
    controller._on_transcription_ready("first second", request_token=1)
    assert not inserter.calls
    assert controller._last_transcript == "first second"
    wait[0] = 0.0
    return controller, app, overlay, inserter, tray


def _correct_transcript(controller, text):
    entry = controller._last_history_entry
    assert controller._history_store.update_entry_text(entry, text) == 1
    controller.on_history_entry_edited(entry, edited_entry(entry, text))


@pytest.mark.parametrize("outcome", ["refused-delivery", "refused-f10", "success"])
@pytest.mark.parametrize("joined", [True, False], ids=["joined", "no-history"])
def test_f10_of_equal_batch_leaves_the_other_windows_stream_insert(
    monkeypatch, tmp_path, joined, outcome
):
    text = "der letzte Satz."
    tail = f" {text}"
    if not joined:
        original_add = TranscriptHistoryStore.add_entry

        def add_entry(store, entry, *args, **kwargs):
            if entry.text == text:
                return False
            return original_add(store, entry, *args, **kwargs)

        monkeypatch.setattr(TranscriptHistoryStore, "add_entry", add_entry)
    controller, _app, overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, fail_texts=(tail,)
    )
    try:
        tokens = []
        batch_parts = ("der letzte", "Satz.") if joined else (text,)
        for _ in batch_parts:
            controller.start_recording()
            controller.stop_recording()
            tokens.append(controller._active_request_token)

        focus = controller._window_focus_helper
        focus.captured, focus.captured_focus, focus.captured_caret = 111, 222, 333
        controller.start_recording()
        controller.stop_recording()
        stream_token = controller._active_request_token
        controller._jobs[stream_token].mode = "streaming"
        controller._stream_text_state.committed_text = "Das ist"
        for token, part in zip(tokens, batch_parts, strict=True):
            controller._on_transcription_ready(part, request_token=token)

        wait_s = PASTE_READ_RECEIPT_WAIT_S
        monkeypatch.setattr(controller, "_paste_pace_wait_s", lambda: wait_s)
        controller._on_transcription_ready(f"Das ist{tail}", request_token=stream_token)
        assert [call[:2] for call in inserter.calls] == [(tail, 333)]
        assert overlay.copy_text == tail

        wait_s = 0.0
        if outcome == "refused-delivery":
            inserter._fail_texts.add(text)
        controller._on_paste_pace_timeout()
        expected = [(tail, 333), (text, 321)]
        if outcome == "refused-delivery":
            assert [row.text for row in controller._repaste_rows()] == [text]
        else:
            if outcome == "refused-f10":
                inserter._fail_texts.add(text)
            controller.repaste_last_transcript()
            expected.append((text, 321))
        assert [call[:2] for call in inserter.calls] == expected
        assert overlay.copy_text == tail
        assert overlay.state_kwargs[-1]["error_action"] == OVERLAY_ERROR_ACTION_INSERT

        focus.current, focus.current_focus, focus.current_caret = 111, 222, 333
        inserter._fail_texts.clear()
        controller.insert_failed_text()
        assert inserter.calls[-1][:2] == (tail, 333)
        assert not controller._insert_action_text
        if outcome == "refused-delivery":
            assert [row.text for row in controller._repaste_rows()] == [text]
    finally:
        controller.shutdown()


def test_whole_f10_retires_its_own_stream_insert_offer(monkeypatch, tmp_path):
    controller, _app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    try:
        inserter._fail_texts.add(" second")
        controller._on_paste_pace_timeout()
        assert overlay.copy_text == " second"

        inserter._fail_texts.clear()
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [" second", "first second"]
        assert overlay.states[-1] == ("Done", "first second")
        assert not controller._insert_action_text
    finally:
        controller.shutdown()


@pytest.mark.parametrize("edit_before_receipt", [True, False])
def test_an_unread_paced_tail_keeps_only_the_missing_part_for_insert(
    monkeypatch, tmp_path, edit_before_receipt
):
    controller, app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    assert [call[0] for call in inserter.calls] == [" second"]
    if edit_before_receipt:
        _correct_transcript(controller, "first revised")
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert len(_rows(overlay)) == 1
    if not edit_before_receipt:
        _correct_transcript(controller, "first revised")
    assert controller._last_transcript == "first revised"
    assert controller._insert_action_text == " revised"
    controller.insert_failed_text()
    assert [call[0] for call in inserter.calls] == [" second", " revised"]
    inserter.settle(app, 102, RECEIPT_READ)
    assert not _rows(overlay)
    controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == "first revised"
    controller.shutdown()


def test_a_doubtful_paced_tail_becomes_one_failed_append(monkeypatch, tmp_path):
    check = FakePasteTargetCheck()
    controller, app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, check
    )
    controller._on_paste_pace_timeout()
    assert check.callbacks
    check.answer(VERDICT_NOT_TEXT_FIELD)
    assert _rows(overlay)[0].startswith("Not in a text field")
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert len(_rows(overlay)) == 1 and _rows(overlay)[0].startswith("Not inserted")
    controller.repaste_last_transcript()
    assert [call[0] for call in inserter.calls] == [" second", " second"]
    assert controller._last_transcript == "first second"
    controller.shutdown()


def test_a_possibly_inserted_tail_blocks_a_whole_transcript_f10(monkeypatch, tmp_path):
    from stt_app.text_inserter import TextMayHaveBeenPastedError

    controller, _app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    attempts = []

    def ambiguous(text, **_kwargs):
        attempts.append(text)
        raise TextMayHaveBeenPastedError("short send")

    monkeypatch.setattr(inserter, "insert_text_with_options", ambiguous)
    controller._on_paste_pace_timeout()
    _correct_transcript(controller, "first latest")
    controller.repaste_last_transcript()
    assert attempts == [" second"]
    assert len(_rows(overlay)) == 1
    assert not controller._insertable_undelivered()
    controller.shutdown()


def test_an_edit_matches_the_prefix_that_reached_the_document(monkeypatch, tmp_path):
    controller, _app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, committed="first."
    )
    _correct_transcript(controller, "first. revised")
    controller._on_paste_pace_timeout()
    assert [call[0] for call in inserter.calls] == [" revised"]
    controller.shutdown()


def test_deleting_an_unread_tail_retires_its_offer_and_queue_row(monkeypatch, tmp_path):
    controller, app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert _rows(overlay)
    _correct_transcript(controller, "first")
    assert not _rows(overlay) and not controller._insert_action_text
    controller.shutdown()


def test_a_late_unread_tail_does_not_take_a_newer_transcript(monkeypatch, tmp_path):
    controller, app, overlay, inserter, tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    controller._set_last_transcript("next", None)
    overlay.set_state("Done", "next")
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert tray and _rows(overlay)
    assert controller._last_transcript == "next" and overlay.detail == "next"
    controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == " second"
    assert controller._last_transcript == "first second"
    controller.shutdown()


def test_an_edit_can_cancel_the_insert_of_an_unread_tail_already_waiting(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert controller._insert_action_text == " second"
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 2.0)
    controller.insert_failed_text()
    _correct_transcript(controller, "first")
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 0.0)
    controller._on_paste_pace_timeout()
    assert [call[0] for call in inserter.calls] == [" second"]
    controller.shutdown()


def test_an_uncertain_retry_of_an_unread_tail_blocks_f10(monkeypatch, tmp_path):
    from stt_app.text_inserter import TextMayHaveBeenPastedError

    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert controller._insert_action_text == " second"
    attempts = []

    def ambiguous(text, **_kwargs):
        attempts.append(text)
        raise TextMayHaveBeenPastedError("short send")

    monkeypatch.setattr(inserter, "insert_text_with_options", ambiguous)
    controller.insert_failed_text()
    controller.repaste_last_transcript()
    assert attempts == [" second"]
    controller.shutdown()


def _unrelated_failure(controller, text):
    from datetime import datetime

    return controller._record_undelivered_insert(
        text,
        may_have_pasted=False,
        created_at=datetime.now().astimezone(),
        history_entry=None,
    )


@pytest.mark.parametrize("other_first", [False, True])
@pytest.mark.parametrize("edit_before_receipt", [False, True])
def test_f10_retries_a_live_suffix_alone_even_with_other_failures(
    monkeypatch, tmp_path, other_first, edit_before_receipt
):
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    if other_first:
        _unrelated_failure(controller, "third")
    controller._on_paste_pace_timeout()
    inserter.settle(app, 101, RECEIPT_UNREAD)
    if not other_first:
        _unrelated_failure(controller, "third")
    controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == " second"
    assert controller._last_transcript == "first second"
    if edit_before_receipt:
        _correct_transcript(controller, "first revised")
    inserter.settle(app, 102, RECEIPT_UNREAD)
    if not edit_before_receipt:
        _correct_transcript(controller, "first revised")
    controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == " revised"
    inserter.settle(app, 103, RECEIPT_READ)
    controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == "third"
    assert not controller._insertable_undelivered()
    controller.shutdown()


def test_a_cleared_done_screen_cannot_bypass_an_uncertain_retry(monkeypatch, tmp_path):
    from stt_app.text_inserter import TextMayHaveBeenPastedError

    controller, app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    overlay.set_state("Idle", "")
    controller.on_overlay_detail_cleared("first second")
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert not controller._insert_action_text
    attempts = []

    def ambiguous(text, **_kwargs):
        attempts.append(text)
        raise TextMayHaveBeenPastedError("short send")

    monkeypatch.setattr(inserter, "insert_text_with_options", ambiguous)
    controller.repaste_last_transcript()
    _correct_transcript(controller, "first latest")
    controller.repaste_last_transcript()
    assert attempts == [" second"]
    controller.shutdown()


def test_uncertain_suffix_retry_spares_a_newer_equal_result_without_history(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        TranscriptHistoryStore, "add_entry", lambda *_args, **_kwargs: False
    )
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    send = inserter.insert_text_with_options
    try:
        controller._on_paste_pace_timeout()
        _dictate(controller, "first second")
        inserter.settle(app, 101, RECEIPT_UNREAD)
        assert [row.text for row in controller._insertable_undelivered()] == [" second"]

        monkeypatch.setattr(
            inserter, "insert_text_with_options", inserter.insert_with_uncertain_outcome
        )
        controller.repaste_last_transcript()
        monkeypatch.setattr(inserter, "insert_text_with_options", send)
        controller.repaste_last_transcript()
        assert [call[0] for call in inserter.calls] == [
            " second",
            "first second",
            " second",
            "first second",
        ]
    finally:
        controller.shutdown()


@pytest.mark.parametrize("checking", [False, True])
def test_a_whole_result_with_the_same_words_cannot_cancel_a_suffix_check(
    monkeypatch, tmp_path, checking
):
    check = FakePasteTargetCheck() if checking else None
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, check
    )
    controller._on_paste_pace_timeout()
    _unrelated_failure(controller, "second")
    controller.repaste_last_transcript()
    assert [call[0] for call in inserter.calls] == [" second", "second"]
    inserter.settle(app, 101, RECEIPT_UNREAD)
    if check:
        check.answer(VERDICT_TEXT_FIELD)
    assert [row.text for row in controller._insertable_undelivered()] == [" second"]
    controller.shutdown()


@pytest.mark.parametrize("repeat_refusal", [True, False])
def test_refused_suffix_keeps_live_punctuation_through_manual_insert_and_edit(
    monkeypatch, tmp_path, repeat_refusal
):
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, committed="first."
    )
    inserter._fail_texts.add(" second")
    controller._on_paste_pace_timeout()
    if repeat_refusal:
        controller.insert_failed_text()
    _correct_transcript(controller, "first. revised")
    inserter._fail_texts.clear()
    controller.insert_failed_text()
    assert inserter.calls[-1][0] == " revised"
    inserter.settle(app, 101, RECEIPT_UNREAD)
    _correct_transcript(controller, "first. latest")
    controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == " latest"
    assert controller._last_transcript == "first. latest"
    controller.shutdown()


@pytest.mark.parametrize("unread", [True, False])
@pytest.mark.parametrize("shown", [False, True])
def test_f10_pressed_before_a_suffix_receipt_tracks_edits_and_recovery(
    monkeypatch, tmp_path, unread, shown
):
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    if shown:
        controller._delivered_after_shown = None
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 2.0)
    controller.repaste_last_transcript()
    _correct_transcript(controller, "first revised")
    inserter.settle(app, 101, RECEIPT_UNREAD if unread else RECEIPT_READ)
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 0.0)
    controller._on_paste_pace_timeout()
    expected = " revised" if unread else "first revised"
    assert [call[0] for call in inserter.calls] == [" second", expected]
    assert not controller._insertable_undelivered()
    assert controller._last_transcript == "first revised"
    controller.shutdown()


def test_a_late_receipt_cannot_revive_the_suffix_of_a_repeated_whole(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    controller.repaste_last_transcript()
    assert [call[0] for call in inserter.calls] == [" second", "first second"]
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert not controller._insertable_undelivered()
    controller.shutdown()


def test_an_uncertain_rowless_insert_blocks_whole_f10(monkeypatch, tmp_path):
    from stt_app.text_inserter import TextMayHaveBeenPastedError

    controller, _app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    inserter._fail_texts.add(" second")
    controller._on_paste_pace_timeout()
    attempts = []

    def ambiguous(text, **_kwargs):
        attempts.append(text)
        raise TextMayHaveBeenPastedError("short send")

    monkeypatch.setattr(inserter, "insert_text_with_options", ambiguous)
    controller.insert_failed_text()
    controller.repaste_last_transcript()
    assert attempts == [" second"]
    controller.shutdown()


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("shown", [False, True])
def test_suffix_recovery_has_a_delivery_identity_even_if_history_rejected_it(
    monkeypatch, tmp_path, held, shown
):
    from stt_app.transcript_history import TranscriptHistoryStore

    def locked(*_args, **_kwargs):
        raise PermissionError("locked history")

    monkeypatch.setattr(TranscriptHistoryStore, "add_entry", locked)
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    assert controller._last_history_entry is None
    if shown:
        controller._delivered_after_shown = None
    if held:
        monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 2.0)
    controller.repaste_last_transcript()
    inserter.settle(app, 101, RECEIPT_UNREAD)
    if held:
        monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 0.0)
        controller._on_paste_pace_timeout()
    assert [call[0] for call in inserter.calls] == [
        " second",
        " second" if held else "first second",
    ]
    assert not controller._insertable_undelivered()
    controller.shutdown()


@pytest.mark.parametrize("when", ["queued", "check", "recovery", "offer"])
def test_editing_only_the_visible_ending_after_live_punctuation_changed(
    monkeypatch, tmp_path, when
):
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, committed="first."
    )
    if when == "offer":
        inserter._fail_texts.add(" second")
    if when != "queued":
        controller._on_paste_pace_timeout()
    if when == "recovery":
        inserter.settle(app, 101, RECEIPT_UNREAD)
    _correct_transcript(controller, "first revised")
    if when == "check":
        inserter.settle(app, 101, RECEIPT_UNREAD)
    if when == "queued":
        controller._on_paste_pace_timeout()
    elif when == "offer":
        controller.insert_failed_text()
    else:
        controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == " revised"
    controller.shutdown()


def test_dismissing_a_late_suffix_row_also_stops_the_f10_already_waiting(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    controller._on_paste_pace_timeout()
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 2.0)
    controller.repaste_last_transcript()
    inserter.settle(app, 101, RECEIPT_UNREAD)
    (row,) = controller._insertable_undelivered()
    controller._dismiss_undelivered(row.row_id)
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 0.0)
    controller._on_paste_pace_timeout()
    assert [call[0] for call in inserter.calls] == [" second"]
    controller.shutdown()


def test_insert_of_a_join_having_the_same_words_as_a_third_entry_cannot_edit_it(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, fail_texts=("one", "two")
    )
    for text in ("one", "two", "one two"):
        _dictate(controller, text)
    inserter.settle(app, 101, RECEIPT_READ)
    assert controller._last_history_entry.text == "one two"
    entries = controller._history_store.load()
    assert len(entries) == 3
    inserter._fail_texts.add("one two")
    controller.repaste_last_transcript()
    assert len(controller._insert_action_rows) == 2
    inserter._fail_texts.clear()
    controller.insert_failed_text()
    assert inserter.calls[-1][0] == "one two"
    assert not controller._insertable_undelivered()
    assert controller._last_history_entry is None
    assert not controller.edit_last_transcript()
    assert controller._history_store.load() == entries
    controller.shutdown()


@pytest.mark.parametrize("clear_all", [True, False])
def test_dismissing_a_doubtful_suffix_stops_its_held_insert(
    monkeypatch, tmp_path, clear_all
):
    check = FakePasteTargetCheck()
    controller, _app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, check
    )
    controller._on_paste_pace_timeout()
    check.answer(VERDICT_NOT_TEXT_FIELD)
    (row,) = controller._insertable_undelivered()
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 2.0)
    controller.insert_failed_text()
    if clear_all:
        controller.clear_transcription_queue()
    else:
        controller.cancel_queued_transcription(row.row_id)
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 0.0)
    controller._on_paste_pace_timeout()
    assert [call[0] for call in inserter.calls] == [" second"]
    assert not controller._insert_action_text
    controller.shutdown()


def test_dismissing_one_part_of_a_held_insert_selects_only_the_remaining_entry(
    monkeypatch, tmp_path
):
    controller, _app, _overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, fail_texts=("one", "two", "one two")
    )
    for text in ("one", "two"):
        _dictate(controller, text)
    controller.repaste_last_transcript()
    first, second = controller._insert_action_rows
    inserter._fail_texts.clear()
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 2.0, raising=False)
    controller.insert_failed_text()
    controller.cancel_queued_transcription(first.row_id)
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 0.0)
    controller._on_paste_pace_timeout()
    assert inserter.calls[-1][0] == "two"
    assert controller._last_history_entry == second.history_entry
    assert not controller._insert_action_text
    controller.shutdown()


def test_late_unread_does_not_revive_an_explicitly_dismissed_suffix(
    monkeypatch, tmp_path
):
    check = FakePasteTargetCheck()
    controller, app, _overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, check
    )
    controller._on_paste_pace_timeout()
    check.answer(VERDICT_NOT_TEXT_FIELD)
    (row,) = controller._insertable_undelivered()
    controller.cancel_queued_transcription(row.row_id)
    inserter.settle(app, 101, RECEIPT_UNREAD)
    assert not controller._insertable_undelivered()
    controller.shutdown()


def test_retry_of_an_identical_but_unrelated_row_keeps_the_other_receipt(
    monkeypatch, tmp_path
):
    controller, app, _overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, fail_texts=("okay.",)
    )
    _dictate(controller, "okay.")
    first = controller._last_history_entry
    inserter._fail_texts.clear()
    _dictate(controller, "okay.")
    second = controller._last_history_entry
    assert first != second
    controller.repaste_last_transcript()
    assert controller._last_history_entry == first
    inserter.settle(app, 101, RECEIPT_UNREAD)
    (missing,) = controller._insertable_undelivered()
    assert missing.history_entry == second
    controller.shutdown()


def test_clear_cancels_the_held_insert_but_keeps_the_separate_queue_row(
    monkeypatch, tmp_path
):
    check = FakePasteTargetCheck()
    controller, _app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path, check
    )
    controller._on_paste_pace_timeout()
    check.answer(VERDICT_NOT_TEXT_FIELD)
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 2.0)
    controller.insert_failed_text()
    overlay.set_state("Idle", "")
    controller.on_overlay_detail_cleared(" second")
    monkeypatch.setattr(inserter, "paste_pace_remaining_s", lambda: 0.0)
    controller._on_paste_pace_timeout()
    assert [call[0] for call in inserter.calls] == [" second"]
    assert len(controller._insertable_undelivered()) == 1
    controller.shutdown()


@pytest.mark.parametrize("warning", ["plain", "status", "failure"])
def test_dismissing_the_visible_tail_removes_its_real_insert_button(
    monkeypatch, tmp_path, warning
):
    from PySide6 import QtWidgets

    from stt_app.main import _connect_overlay_actions
    from stt_app.overlay_ui import OverlayUI

    monkeypatch.setattr("test_controller_paste_target_check.FakeOverlay", OverlayUI)
    controller, app, overlay, inserter, _tray = _waiting_stream_tail(
        monkeypatch, tmp_path
    )
    _connect_overlay_actions(overlay, controller, lambda: None)
    try:
        controller._on_paste_pace_timeout()
        inserter.settle(app, 101, RECEIPT_UNREAD)
        if warning == "status":
            controller.show_overlay_notice("Status")
        if warning == "failure":
            controller.show_overlay_error("Recording unavailable")
        overlay.show()
        app.processEvents()
        assert overlay._insert_button.isVisible()
        row = overlay._queue_rows_layout.itemAt(0).widget()
        dismiss = row.findChild(QtWidgets.QPushButton)
        assert dismiss.text() == "Dismiss"
        dismiss.click()
        app.processEvents()
        assert not overlay._insert_button.isVisible()
        assert not controller._insert_action_text
        if warning == "failure":
            assert "Recording unavailable" in overlay.detail
        assert [call[0] for call in inserter.calls] == [" second"]
    finally:
        controller.shutdown()
        overlay.hide()
        overlay.deleteLater()


def test_late_receipt_does_not_reverse_recovery_order(monkeypatch, tmp_path):
    controller, app, _overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, fail_texts=("second",)
    )
    _dictate(controller, "first")
    _dictate(controller, "second")
    inserter.settle(app, 101, RECEIPT_UNREAD)
    inserter._fail_texts.clear()
    controller.repaste_last_transcript()
    assert inserter.calls[-1][0] == "first second"
    controller.shutdown()


@pytest.mark.parametrize(
    ("earlier_texts", "waiting"),
    [(("first",), False), (("first",), True), (("first", "second"), True)],
    ids=["shown-transcript", "waiting-row", "joined-waiting-rows"],
)
def test_retry_receipt_preserves_capture_order(
    monkeypatch, tmp_path, earlier_texts, waiting
):
    controller, app, _overlay, inserter, _beeps, _tray = _make_with_receipts(
        monkeypatch, tmp_path, fail_texts=earlier_texts if waiting else ()
    )
    try:
        for text in earlier_texts:
            _dictate(controller, text)
        if inserter.pending is not None:
            inserter.settle(app, inserter.pending, RECEIPT_READ)
        inserter._fail_texts.clear()

        # The normal F10 action may send through the clipboard while the
        # later dictation is still transcribing. Its receipt can miss again.
        controller.start_recording()
        controller.stop_recording()
        later_token = controller._active_request_token
        controller.repaste_last_transcript()
        assert inserter.calls[-1][0] == " ".join(earlier_texts)
        assert inserter.pending is not None
        inserter.settle(app, inserter.pending, RECEIPT_UNREAD)

        inserter._fail_texts.add("later")
        controller._on_transcription_ready("later", request_token=later_token)
        assert inserter.calls[-1][0] == "later"
        inserter._fail_texts.clear()
        controller.repaste_last_transcript()
        assert inserter.calls[-1][0] == " ".join((*earlier_texts, "later"))
    finally:
        controller.shutdown()
