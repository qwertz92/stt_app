import logging
from datetime import UTC, datetime

import pytest
from conftest import retire_leftover_overlays
from PySide6 import QtCore, QtGui, QtTest, QtWidgets

import stt_app.overlay_ui as overlay_ui_module
from stt_app import clipboard_copy
from stt_app.config import (
    OVERLAY_ERROR_ACTION_INSERT,
    OVERLAY_ERROR_ACTION_NONE,
    OVERLAY_HEIGHT,
    OVERLAY_INITIAL_DETAIL,
    OVERLAY_MARGIN_X,
    OVERLAY_MARGIN_Y,
    OVERLAY_MAX_HEIGHT,
    OVERLAY_QUEUE_MAX_HEIGHT,
    OVERLAY_STATE_COLORS,
    OVERLAY_WARNING_CHECK_WINDOW,
    OVERLAY_WARNING_LABELS,
    OVERLAY_WARNING_NO_SIGNAL,
    OVERLAY_WARNING_NOT_INSERTED,
    QUEUE_ROW_KIND_TRANSCRIPTION,
    QUEUE_ROW_KIND_UNDELIVERED,
)
from stt_app.controller import DictationController, _UndeliveredInsert
from stt_app.overlay_ui import (
    _QUEUE_CANCEL_BUTTON_HEIGHT,
    _QUEUE_CANCEL_BUTTON_WIDTH,
    _QUEUE_CLEAR_BUTTON_HEIGHT,
    OverlayUI,
)


class _FakeScreen:
    def __init__(self, geometry: QtCore.QRect):
        self._geometry = geometry

    def availableGeometry(self) -> QtCore.QRect:
        return self._geometry


class FakeClipboard:
    def __init__(self):
        self.value = ""

    def setText(self, text: str):
        self.value = text

    def text(self) -> str:
        return self.value


def test_overlay_copy_button_stays_functional_after_repeated_clicks(monkeypatch):
    """The copy button copies, shows feedback, resets, and works again."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)

    overlay = OverlayUI()
    overlay.set_state("Done", "first text")

    overlay._copy_button.click()
    assert fake_clipboard.text() == "first text"
    assert overlay._copy_button.text() == "Copied"
    assert overlay._copy_button.isEnabled()

    # Wait for feedback reset
    QtTest.QTest.qWait(1100)
    assert overlay._copy_button.text() == "Copy"

    # Update text and click again
    overlay.set_state("Done", "second text")
    overlay._copy_button.click()
    assert fake_clipboard.text() == "second text"
    assert overlay._copy_button.text() == "Copied"
    assert overlay._copy_button.isEnabled()


def test_overlay_queue_panel_renders_and_emits_signals():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    # Empty queue hides the panel.
    overlay.set_transcription_queue([])
    assert overlay._queue_visible is False
    assert overlay._queue_widget.isHidden() is True

    canceled: list[int] = []
    cleared: list[bool] = []
    overlay.queue_cancel_requested.connect(canceled.append)
    overlay.queue_clear_requested.connect(lambda: cleared.append(True))

    overlay.set_transcription_queue([(7, "local · small"), (8, "groq · whisper")])
    assert overlay._queue_visible is True
    assert overlay._queue_widget.isHidden() is False
    assert overlay._queue_rows_layout.count() == 2

    first_row = overlay._queue_rows_layout.itemAt(0).widget()
    cancel_button = first_row.findChild(QtWidgets.QPushButton)
    assert cancel_button.text() == "Cancel"
    assert "Cancel this transcription" in cancel_button.toolTip()
    cancel_button.click()
    assert canceled == [7]

    overlay._queue_clear_button.click()
    assert cleared == [True]

    # Emptying again hides the panel.
    overlay.set_transcription_queue([])
    assert overlay._queue_visible is False
    assert overlay._queue_widget.isHidden() is True


def test_overlay_queue_panel_renders_all_rows(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1400, 900))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)

    items = [(token, f"local · {token}") for token in range(18)]
    overlay.set_transcription_queue(items)

    assert overlay._queue_rows_layout.count() == len(items)
    assert overlay.height() > OVERLAY_MAX_HEIGHT
    last_row = overlay._queue_rows_layout.itemAt(len(items) - 1).widget()
    assert last_row is not None
    assert last_row.isHidden() is False


def test_overlay_queue_height_resets_after_queue_finishes():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    initial_size = overlay.size()

    overlay.set_state("Processing", "Transcribing audio...", compact=False)
    processing_size = overlay.size()
    overlay.set_transcription_queue([(7, "local · small"), (8, "groq · whisper")])
    queued_height = overlay.height()
    assert queued_height > processing_size.height()

    overlay.set_state("Listening", "Speak now.", compact=True)
    assert overlay.height() > initial_size.height()

    overlay.set_state("Processing", "Transcribing audio...", compact=False)
    overlay.set_transcription_queue([])
    assert overlay.size() == processing_size

    overlay.set_state("Listening", "Speak now.", compact=True)
    assert overlay.size() == initial_size


def test_overlay_queue_scrolls_and_stays_bounded_with_many_rows(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1400, 1000))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.show()
    app.processEvents()

    overlay.set_state("Processing", "Transcribing audio...", compact=False)
    overlay.set_transcription_queue(
        [(i, f"#{i} - 12:00:00 - local - whisper-large-v3 model") for i in range(24)]
    )
    for _ in range(3):
        app.processEvents()

    # All rows exist, the panel scrolls, and the window stays bounded (does not
    # grow to full screen height like it used to).
    assert overlay._queue_rows_layout.count() == 24
    assert overlay._queue_scroll.verticalScrollBar().maximum() > 0
    assert overlay.height() <= OVERLAY_QUEUE_MAX_HEIGHT + 8
    assert overlay.height() < screen.availableGeometry().height()
    overlay.hide()


@pytest.mark.pixel_exact
def test_overlay_resets_size_after_queue_finishes_with_short_result(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1400, 1000))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.show()
    app.processEvents()
    initial_height = overlay.height()

    overlay.set_state("Processing", "Transcribing audio...", compact=False)
    overlay.set_transcription_queue([(i, f"#{i} file") for i in range(16)])
    for _ in range(3):
        app.processEvents()
    assert overlay.height() > initial_height  # grew for the queue

    # The last queued item finishes: the queue clears and a short result shows.
    # The overlay must return to its original compact size, not stay large.
    overlay.set_transcription_queue([])
    overlay.set_state("Done", "ok")
    for _ in range(3):
        app.processEvents()

    assert abs(overlay.height() - initial_height) <= 8
    overlay.hide()


def test_overlay_copy_button_survives_clipboard_error(monkeypatch):
    """If clipboard.setText() raises, the button must not freeze."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class FailingClipboard:
        def setText(self, text: str):
            raise RuntimeError("clipboard locked")

        def text(self) -> str:
            return ""

    monkeypatch.setattr(clipboard_copy, "_writer", FailingClipboard().setText)

    overlay = OverlayUI()
    overlay.set_state("Done", "some text")
    overlay._copy_button.click()

    # Button should stay enabled and show "Copy" (not "Copied")
    assert overlay._copy_button.isEnabled()
    assert overlay._copy_button.text() == "Copy"


class _PaintCounter(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self.paints = 0

    def eventFilter(self, _watched, event):
        if event.type() == QtCore.QEvent.Type.Paint:
            self.paints += 1
        return False


def test_paint_now_paints_the_new_state_without_the_event_loop():
    """The controller paints "Collecting the microphone's delayed audio"
    right before a stop holds the Qt thread; the paint must happen inside
    the call, since no event loop runs until the stop returns."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    QtWidgets.QApplication.processEvents()
    counter = _PaintCounter()
    overlay.installEventFilter(counter)
    try:
        overlay.set_state("Processing", "Collecting the microphone's delayed audio...")
        overlay.paint_now()

        assert counter.paints >= 1
    finally:
        overlay.removeEventFilter(counter)
        overlay.close()


def test_overlay_copy_button_disabled_when_detail_empty():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_state("Idle", "")

    assert overlay._copy_button.isEnabled() is False
    assert overlay._clear_button.isEnabled() is False


def test_overlay_clear_button_enabled_for_done_text_only():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_state("Listening", "Speak now.")
    assert overlay._clear_button.isEnabled() is False
    assert overlay._edit_button.isEnabled() is False

    overlay.set_state("Done", "transcribed text")
    assert overlay._clear_button.isEnabled() is True
    assert overlay._edit_button.isEnabled() is True


def test_overlay_edit_is_enabled_on_an_offer_the_controller_marks_editable():
    """The Insert offer of a transcript that was not inserted is an Error;
    an edit there is what Insert then pastes (owner's rule 2026-10-09), so
    the controller enables Edit on it. Any other Error keeps it disabled."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_state("Error", "Recording failed.")
    assert overlay._edit_button.isEnabled() is False

    overlay.set_state(
        "Error",
        "Could not insert.\n\nthe transcript",
        copy_text="the transcript",
        error_action=OVERLAY_ERROR_ACTION_INSERT,
        editable=True,
    )
    assert overlay._edit_button.isEnabled() is True
    assert overlay.copy_text == "the transcript"


def test_overlay_edit_button_emits_request():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    emitted = []
    overlay.edit_requested.connect(lambda: emitted.append(True))

    overlay.set_state("Done", "transcribed text")
    overlay._edit_button.click()

    assert emitted == [True]


def test_overlay_clear_button_restores_initial_hint_and_resets_compact_height():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    initial_height = overlay.height()
    initial_width = overlay.width()
    overlay.set_state("Done", "word " * 900)
    large_height = overlay.height()
    assert large_height <= OVERLAY_MAX_HEIGHT

    overlay._clear_button.click()
    QtTest.QTest.qWait(1)

    assert overlay._state_label.text() == "Idle"
    assert overlay._detail_label.text() == OVERLAY_INITIAL_DETAIL
    assert overlay._copy_button.isEnabled() is True
    assert overlay._clear_button.isEnabled() is False
    assert overlay.height() == initial_height
    assert overlay.width() == initial_width
    assert overlay.height() < large_height


def test_overlay_restore_visibility_reasserts_foreground_mode(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    overlay.set_always_on_top(False)
    z_order_calls: list[bool] = []
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    monkeypatch.setattr(
        overlay,
        "_apply_native_z_order",
        lambda: z_order_calls.append(overlay._temporary_foreground_active) or True,
    )

    overlay.hide()
    overlay.restore_visibility()

    assert overlay.isVisible() is True
    assert overlay._temporary_foreground_active is True
    # `showEvent` and the reveal both set it; every call asks for topmost.
    assert z_order_calls and all(z_order_calls)
    assert not bool(overlay.windowFlags() & QtCore.Qt.WindowStaysOnTopHint)


def test_overlay_clear_button_restores_last_idle_detail_text():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_state("Idle", "Hotkey: Ctrl+Shift+Space | Cancel: Ctrl+Shift+Esc")
    overlay.set_state("Done", "transcribed text")

    overlay._clear_button.click()

    assert overlay._state_label.text() == "Idle"
    assert (
        overlay._detail_label.text()
        == "Hotkey: Ctrl+Shift+Space | Cancel: Ctrl+Shift+Esc"
    )


def test_overlay_grows_for_long_text_but_caps_at_max_height():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    short_height = overlay.height()
    assert short_height >= OVERLAY_HEIGHT

    long_text = "word " * 800
    overlay.set_state("Done", long_text)

    assert overlay.height() > short_height
    assert overlay.height() <= OVERLAY_MAX_HEIGHT
    assert overlay._detail_scroll.verticalScrollBar().maximum() > 0


def test_overlay_has_native_event_override():
    """OverlayUI should override nativeEvent for single-click copy on Windows."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    # Verify the method exists and is callable on the subclass
    assert hasattr(overlay, "nativeEvent")
    # nativeEvent should be overridden, not just inherited
    assert type(overlay).nativeEvent is not QtWidgets.QWidget.nativeEvent


def test_overlay_has_show_event_override():
    """OverlayUI should override showEvent to set WS_EX_NOACTIVATE on Windows."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    # Verify the method exists and is overridden
    assert hasattr(overlay, "showEvent")
    assert type(overlay).showEvent is not QtWidgets.QWidget.showEvent
    assert hasattr(overlay, "_apply_noactivate_style")
    assert callable(overlay._apply_noactivate_style)


def test_overlay_control_buttons_follow_state():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_state("Idle", "ready")
    assert overlay._retry_button.isEnabled() is False
    assert overlay._cancel_button.isEnabled() is False

    overlay.set_state("Error", "failed")
    assert overlay._retry_button.isEnabled() is True
    assert overlay._cancel_button.isEnabled() is False

    overlay.set_state("Listening", "active")
    assert overlay._retry_button.isEnabled() is False
    assert overlay._cancel_button.isEnabled() is True


def test_overlay_does_not_reapply_stylesheet_for_same_state():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    class CountingOverlay(OverlayUI):
        def __init__(self):
            self.stylesheet_calls = 0
            super().__init__()

        def setStyleSheet(self, stylesheet: str) -> None:
            self.stylesheet_calls += 1
            super().setStyleSheet(stylesheet)

    overlay = CountingOverlay()
    initial_calls = overlay.stylesheet_calls

    overlay.set_state("Listening", "First", compact=True)
    overlay.set_state("Listening", "Second", compact=True)

    assert overlay.stylesheet_calls == initial_calls + 1


def test_overlay_control_signals_are_emitted():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    got = {"history": 0, "retry": 0, "cancel": 0}
    overlay.history_requested.connect(
        lambda: got.__setitem__("history", got["history"] + 1)
    )
    overlay.retry_requested.connect(lambda: got.__setitem__("retry", got["retry"] + 1))
    overlay.cancel_requested.connect(
        lambda: got.__setitem__("cancel", got["cancel"] + 1)
    )

    # Cancel first: a Cancel right after Retry's slot became Cancel is the
    # double-click case the next tests cover.
    overlay.set_state("Listening", "active")
    overlay._cancel_button.click()
    overlay.set_state("Error", "failed")
    overlay._history_button.click()
    overlay._retry_button.click()

    assert got == {"history": 1, "retry": 1, "cancel": 1}


def _overlay_with_a_controlled_clock(monkeypatch, interval_ms=400):
    """A real overlay whose click-timing clock and double-click interval the
    test sets, so no assertion depends on how fast the machine is."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    clock = {"now": 100.0}
    # The overlay module's own name for the clock, so nothing else that reads
    # `time.monotonic` while the test runs sees it.
    monkeypatch.setattr(overlay_ui_module, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(
        QtWidgets.QApplication, "doubleClickInterval", staticmethod(lambda: interval_ms)
    )
    return OverlayUI(), clock


def test_a_second_click_on_retry_lands_on_cancel_and_is_ignored(monkeypatch):
    """Retry and Cancel share one slot at the same geometry. A double click on
    Retry starts the retry with its first click, which paints Processing and
    puts Cancel under the cursor; the second click then cancelled the retry it
    had just started. Only that click is dropped: a Cancel after the system's
    double-click interval is a deliberate one and works."""
    overlay, clock = _overlay_with_a_controlled_clock(monkeypatch, interval_ms=400)
    canceled: list[bool] = []
    overlay.cancel_requested.connect(lambda: canceled.append(True))
    overlay.set_state("Error", "failed")
    overlay._retry_button.click()
    # What the controller does within that click.
    overlay.set_state("Processing", "Retrying transcription...")

    clock["now"] += 0.2
    overlay._cancel_button.click()
    assert canceled == [], "the second click of a double click canceled the retry"

    clock["now"] += 0.3
    overlay._cancel_button.click()
    assert canceled == [True], "a deliberate Cancel after the interval was dropped"


def test_cancel_works_at_once_when_retry_was_not_clicked(monkeypatch):
    """The guard answers a click on Retry, not every Cancel."""
    overlay, _clock = _overlay_with_a_controlled_clock(monkeypatch)
    canceled: list[bool] = []
    overlay.cancel_requested.connect(lambda: canceled.append(True))
    overlay.set_state("Listening", "active")
    overlay._cancel_button.click()
    overlay.set_state("Processing", "working")
    overlay._cancel_button.click()

    assert canceled == [True, True]


def test_cancel_works_at_once_when_the_error_with_retry_was_left_without_a_click(
    monkeypatch,
):
    """The record hotkey pressed over an Error with Retry paints Listening and
    puts Cancel into Retry's slot, with no click on Retry: a Cancel click within
    the interval is the user's own, since nobody clicked twice."""
    overlay, clock = _overlay_with_a_controlled_clock(monkeypatch)
    canceled: list[bool] = []
    overlay.cancel_requested.connect(lambda: canceled.append(True))
    overlay.set_state("Error", "failed")
    overlay.set_state("Listening", "Listening...")

    clock["now"] += 0.1
    overlay._cancel_button.click()

    assert canceled == [True]


def test_overlay_always_on_top_toggle_updates_state_and_signal():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    emitted: list[bool] = []
    overlay.always_on_top_changed.connect(emitted.append)

    assert overlay.always_on_top is True

    overlay._always_on_top_button.click()
    app.processEvents()

    assert overlay.always_on_top is False
    assert emitted == [False]
    assert overlay._always_on_top_button.text() == "Floating"


class _WindowLifecycleEvents(QtCore.QObject):
    """Counts the events a destroyed-and-recreated native window produces."""

    _KINDS = {
        QtCore.QEvent.Hide: "Hide",
        QtCore.QEvent.Show: "Show",
        QtCore.QEvent.WinIdChange: "WinIdChange",
    }

    def __init__(self) -> None:
        super().__init__()
        self.seen: list[str] = []

    def eventFilter(self, _watched, event):
        kind = self._KINDS.get(event.type())
        if kind is not None:
            self.seen.append(kind)
        return False


def test_overlay_pin_toggle_never_recreates_the_native_window_on_windows(monkeypatch):
    # `setWindowFlags` destroys and recreates the native window: the overlay
    # disappeared and reappeared on every Pinned/Floating click. On Windows
    # topmost is switched by SetWindowPos alone.
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    topmost_requests: list[bool] = []
    monkeypatch.setattr(
        overlay,
        "_apply_native_z_order",
        lambda: topmost_requests.append(overlay._wants_topmost()) or True,
    )
    events = _WindowLifecycleEvents()
    overlay.installEventFilter(events)

    overlay._always_on_top_button.click()
    app.processEvents()
    overlay._always_on_top_button.click()
    app.processEvents()

    assert events.seen == []
    assert topmost_requests == [False, True]
    assert overlay.always_on_top is True


def test_overlay_show_makes_a_pinned_overlay_topmost_natively(monkeypatch):
    # Qt's flag no longer carries topmost on Windows, so the first show (and
    # any later one) must set it.
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    pinned = OverlayUI()
    floating = OverlayUI()
    floating.set_always_on_top(False)
    calls: dict[str, int] = {"pinned": 0, "floating": 0}
    monkeypatch.setattr(
        pinned,
        "_apply_native_z_order",
        lambda: calls.__setitem__("pinned", calls["pinned"] + 1) or True,
    )
    monkeypatch.setattr(
        floating,
        "_apply_native_z_order",
        lambda: calls.__setitem__("floating", calls["floating"] + 1) or True,
    )

    pinned.show()
    floating.show()
    app.processEvents()

    assert calls == {"pinned": 1, "floating": 0}
    pinned.hide()
    floating.hide()


class _FakeZOrderUser32:
    """The user32 calls the overlay's z-order code makes, recorded."""

    def __init__(
        self,
        *,
        foreground: int = 0,
        foreground_class: str = "Chrome_WidgetWin_1",
        foreground_exstyle: int = 0,
        foreground_iconic: bool = False,
    ) -> None:
        self.foreground = foreground
        self.foreground_class = foreground_class
        self.foreground_exstyle = foreground_exstyle
        self.foreground_iconic = foreground_iconic
        self.positions: list[int] = []
        # The window each `positions` entry was placed, to tell one overlay's
        # placements from another's (an overlay of an earlier test that was
        # never closed still hears the application's focus changes).
        self.targets: list[int] = []
        # Insert-after handles SetWindowPos refuses, as it does with
        # ERROR_ACCESS_DENIED behind an elevated window (Task Manager).
        self.refused: set[int] = set()
        # Top to bottom, for GetWindow(GW_HWNDPREV).
        self.z_order: list[int] = []
        # The window under a press, and the top-level window of each child.
        self.window_at = 0
        self.roots: dict[int, int] = {}

    def SetWindowPos(self, hwnd, insert_after, _x, _y, _cx, _cy, flags):
        # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE on every call: the overlay
        # never takes the focus from the window being dictated into.
        assert flags & 0x0013 == 0x0013
        self.positions.append(int(insert_after))
        self.targets.append(int(hwnd))
        return 0 if int(insert_after) in self.refused else 1

    def GetForegroundWindow(self):
        return self.foreground

    def GetWindowLongW(self, hwnd, _index):
        return self.foreground_exstyle if hwnd == self.foreground else 0

    def SetWindowLongW(self, _hwnd, _index, _style):
        return 1

    def IsWindowVisible(self, _hwnd):
        return 1

    def IsIconic(self, hwnd):
        return int(self.foreground_iconic and hwnd == self.foreground)

    def GetClassNameW(self, hwnd, buffer, _size):
        if hwnd != self.foreground:
            return 0
        buffer.value = self.foreground_class
        return len(self.foreground_class)

    def GetWindow(self, hwnd, command):
        assert command == 3  # GW_HWNDPREV: the window above
        if hwnd not in self.z_order:
            return 0
        index = self.z_order.index(hwnd)
        return self.z_order[index - 1] if index else 0

    def WindowFromPoint(self, _point):
        return self.window_at

    def GetAncestor(self, hwnd, flags):
        assert flags == 2  # GA_ROOT
        return self.roots.get(hwnd, hwnd)


_HWND_TOP = 0
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_EDITOR_HWND = 0x5150
_EDITOR_CHILD_HWND = 0x5152
_OTHER_HWND = 0x6160
_RIDEV_INPUTSINK = 0x00000100
_RIDEV_REMOVE = 0x00000001


def test_dropping_topmost_keeps_a_floating_overlay_on_top_of_the_normal_band(
    monkeypatch,
):
    # Directly behind the foreground window (8a72099), a floating overlay was
    # gone the moment Floating was clicked or a reveal ended; the owner wants
    # it above normal windows until the next click (2026-10-09).
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    monkeypatch.setattr(overlay_ui_module, "_overlay_user32", lambda: user32)

    overlay.set_always_on_top(False)
    assert user32.positions == [_HWND_NOTOPMOST]

    user32.positions.clear()
    overlay.reveal_temporarily(duration_ms=20)
    assert user32.positions == [_HWND_TOPMOST]
    QtTest.QTest.qWait(60)
    app.processEvents()
    assert user32.positions == [_HWND_TOPMOST, _HWND_NOTOPMOST]
    overlay.hide()


@pytest.fixture(autouse=True)
def _no_real_focus_window(monkeypatch):
    """No own window is active unless a test says so.

    `OverlayUI` reads the process's real `QGuiApplication.focusWindow()`; a
    window an earlier test of the run left open would otherwise decide where a
    pinned overlay is placed.
    """
    monkeypatch.setattr(OverlayUI, "_active_own_window_handle", lambda self: None)


def _wait_until(condition, timeout_ms: int = 3000) -> bool:
    """Run the event loop until `condition()` holds (PySide6 has no qWaitFor)."""
    waited = 0
    while not condition() and waited < timeout_ms:
        QtTest.QTest.qWait(10)
        waited += 10
    return bool(condition())


def _placements(user32, overlay) -> list[int]:
    """What `SetWindowPos` was given as insert-after for this overlay, in order."""
    hwnd = int(overlay.winId())
    return [
        after
        for target, after in zip(user32.targets, user32.positions, strict=True)
        if target == hwnd
    ]


def _pinned_overlay_with_an_own_dialog(monkeypatch, user32):
    """A shown pinned overlay, a shown dialog of the same application and the
    knob that tells the overlay which window is active."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    overlay = OverlayUI()
    overlay.show()
    dialog = QtWidgets.QDialog()
    dialog.show()
    app.processEvents()
    monkeypatch.setattr(overlay_ui_module, "_overlay_user32", lambda: user32)
    active: list[QtGui.QWindow | None] = [None]
    monkeypatch.setattr(overlay, "_active_own_window_handle", lambda: active[0])
    user32.positions.clear()
    user32.targets.clear()

    def activate(window: QtGui.QWindow | None) -> None:
        active[0] = window
        QtGui.QGuiApplication.instance().focusWindowChanged.emit(window)

    return overlay, dialog, activate


def test_a_pinned_overlay_steps_behind_an_own_window_being_worked_in(monkeypatch):
    # The overlay is topmost above other applications, but it covered the
    # Settings window where they overlap (owner, 2026-11-24). While one of this
    # application's windows is active it goes directly behind that window;
    # when activation leaves, it is topmost again.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    dialog_hwnd = int(dialog.winId())

    activate(dialog.windowHandle())
    assert _placements(user32, overlay)[-1] == dialog_hwnd
    assert _HWND_TOPMOST not in _placements(user32, overlay)

    user32.positions.clear()
    user32.targets.clear()
    activate(None)  # another application, or the last own window closed
    assert _placements(user32, overlay) == [_HWND_TOPMOST]
    overlay.hide()
    dialog.close()


def test_a_live_session_stays_topmost_over_an_own_window(monkeypatch):
    # The recording indicator is the application's main feedback: it must not
    # vanish behind Settings while the user dictates into one of its fields.
    # Only an idle pinned overlay steps behind; when the session ends it does.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    dialog_hwnd = int(dialog.winId())
    activate(dialog.windowHandle())
    assert _placements(user32, overlay)[-1] == dialog_hwnd

    for state in ("Listening", "Processing", "Done", "Error"):
        overlay.set_state(state, "x")
        assert _placements(user32, overlay)[-1] == _HWND_TOPMOST, state
        overlay.set_state("Idle", "ready")
        assert _placements(user32, overlay)[-1] == dialog_hwnd, state
    overlay.hide()
    dialog.close()


def test_a_waiting_row_keeps_the_idle_overlay_topmost_over_an_own_window(monkeypatch):
    # A "Not inserted" row with its Insert/Dismiss button, a transcription in
    # the queue and the not-inserted badge wait for the user and are shown
    # nowhere else; behind Settings or History they would be invisible.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    dialog_hwnd = int(dialog.winId())
    activate(dialog.windowHandle())
    assert _placements(user32, overlay)[-1] == dialog_hwnd

    undelivered = overlay_ui_module.QUEUE_ROW_KIND_UNDELIVERED
    overlay.set_transcription_queue([(7, "Not inserted", undelivered)])
    assert _placements(user32, overlay)[-1] == _HWND_TOPMOST
    overlay.set_transcription_queue([])
    assert _placements(user32, overlay)[-1] == dialog_hwnd

    overlay.set_not_inserted_badge("1 not inserted")
    assert _placements(user32, overlay)[-1] == _HWND_TOPMOST
    overlay.set_not_inserted_badge("")
    assert _placements(user32, overlay)[-1] == dialog_hwnd

    overlay.set_transcription_queue([(8, "Transcribing", "transcription")])
    overlay.set_not_inserted_badge("1 not inserted")
    overlay.set_transcription_queue([])
    assert _placements(user32, overlay)[-1] == _HWND_TOPMOST, "the badge still waits"
    overlay.set_not_inserted_badge("")
    assert _placements(user32, overlay)[-1] == dialog_hwnd, "the last one went away"
    overlay.hide()
    dialog.close()


def test_a_reveal_while_an_own_window_is_active_is_topmost(monkeypatch):
    # A reveal the user asked for (tray click, a recording's reveal) must be
    # visible; when it ends the idle pinned overlay steps behind again.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    dialog_hwnd = int(dialog.winId())
    activate(dialog.windowHandle())

    overlay.reveal_temporarily(duration_ms=20)
    assert overlay.isVisible()
    assert _placements(user32, overlay)[-1] == _HWND_TOPMOST

    assert _wait_until(lambda: not overlay._temporary_foreground_active)
    assert _placements(user32, overlay)[-1] == dialog_hwnd
    overlay.hide()
    dialog.close()


def test_opening_an_own_window_after_a_reveal_ends_the_reveal(monkeypatch):
    # The tray's double-click: the first click reveals, the second opens
    # Settings, which then gets the front.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    overlay.reveal_temporarily(duration_ms=60_000)
    # A pinned overlay's reveal is a real reveal now (it was a no-op before):
    # it holds the topmost state and has a timer to end it.
    assert overlay._temporary_foreground_active is True
    assert overlay._temporary_foreground_timer.isActive()
    assert _placements(user32, overlay)[-1] == _HWND_TOPMOST

    activate(dialog.windowHandle())

    assert overlay._temporary_foreground_active is False
    assert not overlay._temporary_foreground_timer.isActive()
    assert _placements(user32, overlay)[-1] == int(dialog.winId())
    overlay.hide()
    dialog.close()


def test_a_floating_overlay_reveals_and_runs_sessions_as_before(monkeypatch):
    # With the setting off nothing differs: a reveal is topmost, its end is
    # NOTOPMOST, and no own window is ever a reference.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    overlay.set_always_on_top(False)
    activate(dialog.windowHandle())
    user32.positions.clear()
    user32.targets.clear()

    overlay.reveal_temporarily(duration_ms=20)
    overlay.set_state("Listening", "x")
    assert _wait_until(lambda: not overlay._temporary_foreground_active)

    assert set(_placements(user32, overlay)) <= {_HWND_TOPMOST, _HWND_NOTOPMOST}
    assert _placements(user32, overlay)[0] == _HWND_TOPMOST
    assert _placements(user32, overlay)[-1] == _HWND_NOTOPMOST
    overlay.hide()
    dialog.close()


def test_a_stale_own_window_falls_back_to_topmost_for_that_call_only(monkeypatch):
    # The own window closed meanwhile, so SetWindowPos refuses it as a
    # reference. The overlay is plain topmost then, and the failure must not
    # switch the Qt window-flag fallback on (permanently topmost over everything,
    # window recreated).
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    user32.refused.add(int(dialog.winId()))

    activate(dialog.windowHandle())

    assert _placements(user32, overlay) == [int(dialog.winId()), _HWND_TOPMOST]
    assert overlay._topmost_uses_window_flag is False
    overlay.hide()
    dialog.close()


def test_the_overlay_state_follows_activation_not_a_count_of_events(monkeypatch):
    # A missed event cannot strand the overlay out of the topmost band: the
    # next placement asks which window is active instead of remembering.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    activate(dialog.windowHandle())
    user32.positions.clear()
    user32.targets.clear()
    monkeypatch.setattr(overlay, "_active_own_window_handle", lambda: None)

    overlay._apply_window_flags()  # no focus event was delivered

    assert _placements(user32, overlay) == [_HWND_TOPMOST]
    overlay.hide()
    dialog.close()


def test_a_missed_focus_event_is_repaired_by_the_periodic_recheck(monkeypatch):
    # Measured with real windows: after the own dialog closed, no focus event
    # reached the overlay and it stayed out of the topmost band.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    activate(dialog.windowHandle())
    user32.positions.clear()
    user32.targets.clear()
    overlay._recheck_own_window()
    assert _placements(user32, overlay) == [], "nothing changed: nothing is placed"

    monkeypatch.setattr(overlay, "_active_own_window_handle", lambda: None)
    overlay._recheck_own_window()  # the dialog closed, no event was delivered

    assert _placements(user32, overlay) == [_HWND_TOPMOST]
    overlay.hide()
    dialog.close()


def test_a_floating_overlay_ignores_the_activation_of_own_windows(monkeypatch):
    # With the setting off nothing changes: not topmost, so there is nothing
    # to step back from.
    user32 = _FakeZOrderUser32(foreground=_OTHER_HWND)
    overlay, dialog, activate = _pinned_overlay_with_an_own_dialog(monkeypatch, user32)
    overlay.set_always_on_top(False)
    user32.positions.clear()
    user32.targets.clear()

    activate(dialog.windowHandle())
    activate(None)

    assert _placements(user32, overlay) == []
    overlay.hide()
    dialog.close()


def _floating_overlay_above_the_editor(monkeypatch, user32):
    """A shown overlay switched to Floating, above the foreground editor."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    monkeypatch.setattr(overlay_ui_module, "_overlay_user32", lambda: user32)
    overlay.set_always_on_top(False)
    hwnd = int(overlay.winId())
    user32.z_order = [hwnd, _EDITOR_HWND, _OTHER_HWND]
    user32.roots = {_EDITOR_CHILD_HWND: _EDITOR_HWND}
    user32.positions.clear()
    return overlay, hwnd


def test_a_click_into_the_active_window_puts_the_floating_overlay_behind_it(
    monkeypatch, raw_mouse_input_calls
):
    # Clicking into the window that is already active does not raise it
    # (Windows raises only on activation): the editor stayed under the
    # overlay until it was minimised and restored.
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    overlay, hwnd = _floating_overlay_above_the_editor(monkeypatch, user32)
    assert raw_mouse_input_calls.registrations == [(_RIDEV_INPUTSINK, hwnd)]
    user32.window_at = _EDITOR_CHILD_HWND

    overlay._on_desktop_mouse_press(40, 50)

    assert user32.positions == [_EDITOR_HWND]
    assert raw_mouse_input_calls.registrations[-1] == (_RIDEV_REMOVE, None)
    overlay.hide()


@pytest.mark.parametrize(
    ("pressed", "fake_kwargs", "overlay_below_editor", "moved_to", "watching"),
    [
        # The overlay's own buttons: it must stay where the user is looking.
        ("overlay", {}, False, [], True),
        # An inactive window: activating it raises it above the overlay.
        ("other", {}, False, [], True),
        # Behind the desktop the overlay would be invisible.
        ("editor", {"foreground_class": "Progman"}, False, [], True),
        # Behind a topmost window the overlay would join the topmost band.
        ("editor", {"foreground_exstyle": 0x00000008}, False, [], True),
        ("editor", {"foreground_iconic": True}, False, [], True),
        # Something already came above the overlay: nothing left to wait for.
        ("editor", {}, True, [], False),
        # Refused behind an elevated window: it stays above it, waiting.
        ("editor", {"refused": True}, False, [_EDITOR_HWND], True),
    ],
    ids=[
        "overlay",
        "inactive-window",
        "desktop",
        "topmost",
        "minimised",
        "already-below",
        "refused",
    ],
)
def test_a_click_moves_the_overlay_only_from_above_the_foreground_window_clicked(
    monkeypatch,
    raw_mouse_input_calls,
    pressed,
    fake_kwargs,
    overlay_below_editor,
    moved_to,
    watching,
):
    refused = fake_kwargs.pop("refused", False)
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND, **fake_kwargs)
    overlay, hwnd = _floating_overlay_above_the_editor(monkeypatch, user32)
    if refused:
        user32.refused.add(_EDITOR_HWND)
    if overlay_below_editor:
        user32.z_order = [_EDITOR_HWND, hwnd, _OTHER_HWND]
    user32.window_at = {
        "overlay": hwnd,
        "other": _OTHER_HWND,
        "editor": _EDITOR_CHILD_HWND,
    }[pressed]

    overlay._on_desktop_mouse_press(40, 50)

    assert user32.positions == moved_to
    last = raw_mouse_input_calls.registrations[-1]
    assert last == ((_RIDEV_INPUTSINK, hwnd) if watching else (_RIDEV_REMOVE, None))
    overlay.hide()


def test_presses_are_watched_only_while_a_floating_overlay_waits_above(
    monkeypatch, raw_mouse_input_calls
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    monkeypatch.setattr(overlay_ui_module, "_overlay_user32", lambda: user32)
    overlay = OverlayUI()
    calls = raw_mouse_input_calls.registrations
    watch = (_RIDEV_INPUTSINK, int(overlay.winId()))
    remove = (_RIDEV_REMOVE, None)

    overlay.show()
    app.processEvents()
    assert calls == []  # pinned
    overlay.set_always_on_top(False)
    assert calls == [watch]
    overlay.reveal_temporarily(duration_ms=20)
    assert calls == [watch, remove]  # topmost while revealed
    QtTest.QTest.qWait(60)
    app.processEvents()
    assert calls == [watch, remove, watch]
    overlay.hide()
    assert calls == [watch, remove, watch, remove]
    # A floating overlay shown again appears on top of the normal band.
    overlay.show()
    app.processEvents()
    assert calls == [watch, remove, watch, remove, watch]
    overlay.set_always_on_top(True)
    assert calls == [watch, remove, watch, remove, watch, remove]
    overlay.hide()
    overlay.shutdown()
    assert calls[-1] == remove


def test_a_raw_mouse_press_reaches_the_click_handler_with_its_cursor_position(
    monkeypatch,
):
    import ctypes.wintypes

    from shiboken6 import VoidPtr

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    overlay, hwnd = _floating_overlay_above_the_editor(monkeypatch, user32)
    presses: list[tuple[int, int]] = []
    monkeypatch.setattr(
        overlay, "_on_desktop_mouse_press", lambda x, y: presses.append((x, y))
    )
    button_down = [True]
    monkeypatch.setattr(
        overlay_ui_module.raw_mouse_input,
        "mouse_button_pressed",
        lambda _lparam: button_down[0],
    )
    msg = ctypes.wintypes.MSG()
    msg.hWnd = hwnd
    msg.message = 0x00FF  # WM_INPUT
    msg.lParam = 0x77
    msg.pt = ctypes.wintypes.POINT(321, 654)

    overlay.nativeEvent(b"windows_generic_MSG", VoidPtr(ctypes.addressof(msg)))
    button_down[0] = False  # a movement
    overlay.nativeEvent(b"windows_generic_MSG", VoidPtr(ctypes.addressof(msg)))
    app.processEvents()

    assert presses == [(321, 654)]
    overlay.hide()


_POPUP_HWND = 0x7070


def _close_menu(overlay, menu_name):
    """Close one of the overlay's menus the way Qt does: `aboutToHide`."""
    if menu_name == "detail":
        # Built and run inside `_show_detail_context_menu`; `exec` returns
        # once the popup has hidden. Patching `QMenu.exec` itself does not
        # reach the call (the real modal popup ran), a subclass does.
        class _ClosingMenu(QtWidgets.QMenu):
            def exec(self, *_args):
                self.aboutToHide.emit()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(overlay_ui_module.QtWidgets, "QMenu", _ClosingMenu)
            overlay._show_detail_context_menu(QtCore.QPoint(1, 1))
    else:
        getattr(overlay, menu_name).aboutToHide.emit()
    QtWidgets.QApplication.instance().processEvents()


@pytest.mark.parametrize("menu_name", ["_language_menu", "_microphone_menu", "detail"])
def test_a_closed_menu_puts_the_waiting_overlay_back_above_the_editor(
    monkeypatch, raw_mouse_input_calls, menu_name
):
    # The popup is activated; when it closes, Windows re-activates the editor
    # and raises it above the floating overlay (measured 2026-10-10), which
    # then sat below the editor although nobody clicked into it.
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    overlay, hwnd = _floating_overlay_above_the_editor(monkeypatch, user32)

    _close_menu(overlay, menu_name)

    # HWND_NOTOPMOST does nothing to a window that is not topmost already.
    assert user32.positions == [_HWND_TOP]
    assert raw_mouse_input_calls.registrations[-1] == (_RIDEV_INPUTSINK, hwnd)
    overlay.hide()


def test_a_closed_menu_leaves_an_overlay_alone_that_no_longer_waits(monkeypatch):
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    overlay, _hwnd = _floating_overlay_above_the_editor(monkeypatch, user32)
    user32.window_at = _EDITOR_CHILD_HWND
    overlay._on_desktop_mouse_press(40, 50)  # behind the editor now
    user32.positions.clear()

    _close_menu(overlay, "_language_menu")

    assert user32.positions == []
    overlay.hide()


@pytest.mark.parametrize(
    ("pressed", "moved_to"),
    [
        # The press that closed the menu landed in the editor: it goes behind.
        ("editor", [_HWND_TOP, _EDITOR_HWND]),
        # A menu item: the overlay stays above the editor.
        ("popup", [_HWND_TOP]),
    ],
)
def test_a_press_while_a_menu_is_open_is_judged_after_the_menu_closed(
    monkeypatch, raw_mouse_input_calls, pressed, moved_to
):
    # While the popup is open it is the foreground window, and the editor is
    # raised only when the popup closes; judged at once, a press into the
    # editor would be dropped and the overlay put back above the editor.
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    overlay, hwnd = _floating_overlay_above_the_editor(monkeypatch, user32)
    popup = overlay._language_menu
    monkeypatch.setattr(QtWidgets.QApplication, "activePopupWidget", lambda: popup)
    user32.window_at = {"editor": _EDITOR_CHILD_HWND, "popup": _POPUP_HWND}[pressed]

    overlay._on_desktop_mouse_press(40, 50)
    assert user32.positions == []

    monkeypatch.setattr(QtWidgets.QApplication, "activePopupWidget", lambda: None)
    user32.window_at = 0  # the popup is gone from under the press point
    _close_menu(overlay, "_language_menu")

    assert user32.positions == moved_to
    still_waiting = pressed == "popup"
    last = raw_mouse_input_calls.registrations[-1]
    assert last == (
        (_RIDEV_INPUTSINK, hwnd) if still_waiting else (_RIDEV_REMOVE, None)
    )
    overlay.hide()


def test_a_press_during_a_popup_that_is_not_the_overlays_is_not_kept(monkeypatch):
    # Only the overlay's own menus judge a stored press when they close; one
    # kept for another popup (the QSystemTrayIcon fallback menu) was never
    # judged and later sent the overlay behind without a click.
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    overlay, _hwnd = _floating_overlay_above_the_editor(monkeypatch, user32)
    foreign = QtWidgets.QMenu()
    monkeypatch.setattr(QtWidgets.QApplication, "activePopupWidget", lambda: foreign)
    user32.window_at = _EDITOR_CHILD_HWND

    overlay._on_desktop_mouse_press(40, 50)

    assert overlay._press_during_menu == 0
    foreign.deleteLater()
    overlay.hide()


def test_a_hidden_overlay_does_not_wait_for_a_click(monkeypatch, raw_mouse_input_calls):
    # Startup applies a saved "Floating" before the first show.
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    overlay = OverlayUI()
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    monkeypatch.setattr(overlay_ui_module, "_overlay_user32", lambda: user32)

    overlay.set_always_on_top(False)

    assert user32.positions == [_HWND_NOTOPMOST]
    assert raw_mouse_input_calls.registrations == []
    assert overlay.isVisible() is False


def test_an_overlay_left_revealed_does_not_act_once_the_suite_retired_it(
    monkeypatch, raw_mouse_input_calls
):
    # What `conftest._no_overlay_outlives_its_test` does after every test. The
    # overlay of an earlier test, floating, shown and revealed, ended its
    # reveal inside a later test on the release runner (2026-11-26): it called
    # that test's `SetWindowPos` fake and registered its own window for mouse
    # raw input in that test's recorder.
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    user32 = _FakeZOrderUser32(foreground=_EDITOR_HWND)
    monkeypatch.setattr(overlay_ui_module, "_overlay_user32", lambda: user32)
    overlay = OverlayUI()
    overlay.set_always_on_top(False)
    overlay.show()
    overlay.reveal_temporarily(40)
    app.processEvents()
    assert overlay._temporary_foreground_timer.isActive()

    retire_leftover_overlays()
    user32.positions.clear()
    raw_mouse_input_calls.registrations.clear()
    QtTest.QTest.qWait(120)  # well past the reveal's 40 ms

    assert overlay.isVisible() is False
    assert user32.positions == []
    assert raw_mouse_input_calls.registrations == []


def test_overlay_initial_window_flags_are_not_reapplied(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    reapplied = []
    monkeypatch.setattr(overlay, "setWindowFlags", reapplied.append)

    overlay._apply_window_flags()

    assert reapplied == []


def test_overlay_reveal_temporarily_does_not_rebuild_non_pinned_window(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    overlay.set_always_on_top(False)
    rebuilt_flags: list[QtCore.Qt.WindowType] = []
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    monkeypatch.setattr(overlay, "_apply_native_z_order", lambda: True)
    monkeypatch.setattr(overlay, "setWindowFlags", rebuilt_flags.append)

    overlay.reveal_temporarily(duration_ms=50)

    assert overlay._temporary_foreground_active is True
    assert rebuilt_flags == []
    assert not bool(overlay.windowFlags() & QtCore.Qt.WindowStaysOnTopHint)
    QtTest.QTest.qWait(80)
    app.processEvents()
    assert overlay.always_on_top is False
    assert overlay._temporary_foreground_active is False
    assert rebuilt_flags == []


@pytest.mark.parametrize("make_topmost", ["reveal", "pin"])
def test_overlay_falls_back_to_the_qt_topmost_flag_when_set_window_pos_fails(
    monkeypatch, make_topmost
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    overlay.set_always_on_top(False)
    monkeypatch.setattr(overlay_ui_module.sys, "platform", "win32")
    monkeypatch.setattr(overlay, "_apply_native_z_order", lambda: False)

    if make_topmost == "reveal":
        overlay.reveal_temporarily(duration_ms=50)
    else:
        overlay.set_always_on_top(True)

    assert overlay._topmost_uses_window_flag is True
    assert bool(overlay.windowFlags() & QtCore.Qt.WindowStaysOnTopHint)
    if make_topmost == "reveal":
        QtTest.QTest.qWait(80)
        app.processEvents()
    else:
        overlay.set_always_on_top(False)
    assert overlay._topmost_uses_window_flag is False
    assert not bool(overlay.windowFlags() & QtCore.Qt.WindowStaysOnTopHint)
    overlay.hide()


def test_overlay_shrinks_after_long_transcription():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    initial_height = overlay.height()

    overlay.set_state("Done", "word " * 900)
    large_height = overlay.height()
    assert large_height <= OVERLAY_MAX_HEIGHT

    overlay.set_state("Listening", "Speak now.")
    assert overlay.height() == initial_height
    assert overlay.height() < large_height
    assert overlay.height() >= OVERLAY_HEIGHT


def test_overlay_record_button_toggles_caption_and_emits():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    emitted: list[int] = []
    overlay.record_toggle_requested.connect(lambda: emitted.append(1))

    assert overlay._record_button.text() == overlay_ui_module.RECORD_BUTTON_START_TEXT

    overlay.set_state("Listening", "Speak now.")
    assert overlay._record_button.text() == overlay_ui_module.RECORD_BUTTON_STOP_TEXT
    assert overlay._record_button.isEnabled() is True

    overlay._record_button.click()
    overlay.set_state("Processing", "Transcribing audio...")

    assert emitted == [1]
    assert overlay._record_button.text() == overlay_ui_module.RECORD_BUTTON_START_TEXT


def test_overlay_cancel_and_retry_share_one_slot_without_resizing():
    """Only the applicable action is shown, and the row width stays constant."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_state("Listening", "Speak now.")
    listening_width = overlay._controls_widget.sizeHint().width()
    assert overlay._cancel_button.isHidden() is False
    assert overlay._retry_button.isHidden() is True
    assert overlay._cancel_button.isEnabled() is True

    overlay.set_state("Error", "Transcription failed.")
    assert overlay._cancel_button.isHidden() is True
    assert overlay._retry_button.isHidden() is False
    assert overlay._retry_button.isEnabled() is True
    assert overlay._controls_widget.sizeHint().width() == listening_width

    overlay.set_state("Done", "transcribed text")
    assert overlay._cancel_button.isHidden() is False
    assert overlay._cancel_button.isEnabled() is False
    assert overlay._controls_widget.sizeHint().width() == listening_width

    # A failed insertion has no failed transcription to retry, so the slot
    # offers inserting the transcript again instead.
    overlay.set_state(
        "Error",
        "Insertion failed.",
        error_action=OVERLAY_ERROR_ACTION_INSERT,
    )
    assert overlay._insert_button.isHidden() is False
    assert overlay._insert_button.isEnabled() is True
    assert overlay._retry_button.isHidden() is True
    assert overlay._cancel_button.isHidden() is True
    assert overlay._controls_widget.sizeHint().width() == listening_width

    inserts: list[int] = []
    overlay.insert_again_requested.connect(lambda: inserts.append(1))
    overlay._insert_button.click()
    assert inserts == [1]


def test_overlay_copy_uses_copy_text_override(monkeypatch):
    """An error detail may embed the transcript; Copy must yield only it."""
    fake_clipboard = FakeClipboard()
    monkeypatch.setattr(clipboard_copy, "_writer", fake_clipboard.setText)
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_state(
        "Error",
        "Insertion failed.\n\ntranscribed text",
        copy_text="transcribed text",
    )
    overlay._copy_button.click()

    assert fake_clipboard.text() == "transcribed text"

    overlay.set_state("Done", "plain transcript")
    overlay._copy_button.click()

    assert fake_clipboard.text() == "plain transcript"


def test_batched_update_resizes_once_instead_of_shrinking_and_growing():
    """Finishing a transcription must be one visual step, not two.

    The queue row is cleared before the transcript is published; applied
    separately the overlay shrinks for the empty queue and grows again for the
    text, which reads as a stutter and shows the old content at the new size.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()

    sizes: list[int] = []
    overlay.resizeEvent = (  # type: ignore[method-assign]
        lambda event, _base=overlay.resizeEvent: (
            sizes.append(event.size().height()),
            _base(event),
        )[1]
    )

    overlay.set_state("Processing", "Transcribing audio...")
    overlay.set_transcription_queue([(1, "#1 - local - cohere")])
    for _ in range(4):
        app.processEvents()
    queued_height = overlay.height()
    sizes.clear()

    with overlay.batched_update():
        overlay.set_transcription_queue([])
        overlay.set_state("Done", "word " * 200)
    for _ in range(4):
        app.processEvents()

    assert overlay.height() != queued_height
    assert sizes == [overlay.height()]
    overlay.hide()


@pytest.mark.pixel_exact
def test_overlay_error_after_long_transcript_restores_compact_height():
    """A short error must not inherit the expanded transcript height.

    The window's minimum size is only refreshed when the layout is activated,
    so an expanded transcript used to keep the overlay large while the state
    switched to Error (typically an insertion failure).
    """
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    initial_height = overlay.height()

    overlay.set_state("Done", "word " * 900)
    expanded_height = overlay.height()
    assert expanded_height > initial_height

    overlay.set_state("Error", "Insertion failed: target window rejected paste.")

    assert overlay.height() == initial_height
    assert overlay.height() < expanded_height


def test_overlay_never_exceeds_max_height_including_container_border():
    """The styled container's border must be part of the height budget."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_state("Done", "word " * 900)

    assert overlay.height() <= OVERLAY_MAX_HEIGHT
    assert overlay.height() >= overlay.minimumSizeHint().height()


@pytest.mark.pixel_exact
def test_overlay_reset_position_preserves_expanded_result_size():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    initial_size = overlay.size()
    overlay.set_state("Done", "word " * 900)
    expanded_size = overlay.size()
    assert expanded_size.height() > initial_size.height()
    requested_position = QtCore.QPoint(120, 80)
    overlay.set_initial_position(requested_position)
    overlay.move(340, 260)

    overlay.reset_position()

    expected_position = QtCore.QPoint(requested_position)
    screen = QtGui.QGuiApplication.screenAt(requested_position)
    if screen is None:
        screen = overlay._current_screen()
    if screen is not None:
        expected_position = overlay._clamp_point_to_screen(expected_position, screen)

    assert overlay.pos() == expected_position
    assert overlay.size() == expanded_size


def test_overlay_screen_change_normalizes_runaway_width(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1400, 900))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)

    overlay.resize(32767, overlay.height())
    overlay._on_screen_changed(screen)

    assert overlay.width() == overlay._target_window_width()
    assert overlay.frameGeometry().right() <= screen.availableGeometry().right()


def test_overlay_reset_position_normalizes_runaway_width(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1400, 900))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.set_state("Done", "word " * 900)
    overlay.set_initial_position(QtCore.QPoint(120, 80))
    overlay.resize(32767, overlay.height())

    overlay.reset_position()

    assert overlay.width() == overlay._target_window_width()
    assert overlay.pos().x() >= screen.availableGeometry().left()


def test_overlay_processing_restores_initial_height_after_long_text():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    initial_height = overlay.height()

    overlay.set_state("Done", "word " * 900)
    assert overlay.height() > initial_height

    overlay.set_state("Processing", "Retrying transcription...")

    assert overlay.height() == initial_height


@pytest.mark.pixel_exact
def test_overlay_reset_position_uses_current_screen_corner(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    first_screen = _FakeScreen(QtCore.QRect(0, 0, 800, 600))
    second_screen = _FakeScreen(QtCore.QRect(1000, 0, 800, 600))
    overlay.move_to_corner("top-right", screen=first_screen)
    overlay.move(1180, 220)
    monkeypatch.setattr(overlay, "_current_screen", lambda: second_screen)

    overlay.reset_position()

    expected_x = (
        second_screen.availableGeometry().right() - overlay.width() - OVERLAY_MARGIN_X
    )
    expected_y = second_screen.availableGeometry().top() + OVERLAY_MARGIN_Y
    assert overlay.pos() == QtCore.QPoint(expected_x, expected_y)


@pytest.mark.pixel_exact
def test_overlay_apply_corner_setting_keeps_dragged_position(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 800, 600))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.move_to_corner("top-right", screen=screen)
    dragged = QtCore.QPoint(120, 220)
    overlay.move(dragged)
    overlay._manual_positioned = True

    overlay.apply_corner_setting("top-right")

    assert overlay.pos() == dragged


@pytest.mark.pixel_exact
def test_overlay_apply_corner_setting_moves_when_corner_changes(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 800, 600))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.move_to_corner("top-right", screen=screen)
    overlay.move(120, 220)
    overlay._manual_positioned = True

    overlay.apply_corner_setting("top-left")

    expected = QtCore.QPoint(
        screen.availableGeometry().left() + OVERLAY_MARGIN_X,
        screen.availableGeometry().top() + OVERLAY_MARGIN_Y,
    )
    assert overlay.pos() == expected


def test_overlay_bottom_corner_resize_stays_within_current_screen(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 460, 260))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.move_to_corner("bottom-right", screen=screen)

    overlay.set_state("Done", "word " * 900)

    assert overlay.frameGeometry().bottom() <= screen.availableGeometry().bottom()
    assert overlay.frameGeometry().right() <= screen.availableGeometry().right()


def test_overlay_opacity_slider_emits_clamped_values():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    emitted: list[int] = []
    overlay.opacity_changed.connect(emitted.append)

    overlay.set_opacity_percent(5, emit_signal=False)
    assert round(overlay.windowOpacity() * 100) == 25

    overlay._opacity_slider.setValue(80)
    assert emitted[-1] == 80
    assert round(overlay.windowOpacity() * 100) == 80


def test_overlay_language_button_selects_supported_language():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    emitted: list[str] = []
    overlay.language_changed.connect(emitted.append)

    overlay.set_language_options(("auto", "de", "en"), "de")

    assert overlay._language_button.text() == "Lang: German"
    assert overlay._language_button.isEnabled() is True
    german_action = next(
        action
        for action in overlay._language_menu.actions()
        if action.text() == "German"
    )
    german_action.trigger()
    assert next(
        action
        for action in overlay._language_menu.actions()
        if action.text() == "German"
    ).isChecked()
    english_action = next(
        action
        for action in overlay._language_menu.actions()
        if action.text() == "English"
    )
    english_action.trigger()

    assert emitted == ["en"]
    assert overlay._language_button.text() == "Lang: English"


@pytest.mark.pixel_exact
def test_overlay_language_button_draws_centered_chevron_and_opens_menu(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_language_options(("auto", "de", "en"), "de")
    overlay.show()
    app.processEvents()
    button = overlay._language_button
    arrow_rect = button._menu_arrow_rect()
    popup_positions: list[QtCore.QPoint] = []
    monkeypatch.setattr(overlay._language_menu, "popup", popup_positions.append)
    image = QtGui.QImage(button.size(), QtGui.QImage.Format_ARGB32)
    image.fill(QtCore.Qt.transparent)
    button.render(image)
    arrow_pixels = [
        QtCore.QPoint(x, y)
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y) == button._ARROW_COLOR
    ]

    button.click()

    assert button.menu() is None
    assert arrow_pixels
    assert all(arrow_rect.contains(point) for point in arrow_pixels)
    assert arrow_rect.center().y() == button.contentsRect().center().y()
    assert (
        abs(
            min(point.y() for point in arrow_pixels)
            + max(point.y() for point in arrow_pixels)
            - 2 * arrow_rect.center().y()
        )
        <= 1
    )
    assert popup_positions == [button.mapToGlobal(QtCore.QPoint(0, button.height()))]


@pytest.mark.pixel_exact
def test_overlay_record_button_indicator_stays_centered_in_both_states():
    """The state indicator is painted, not typed.

    "●"/"■" sit on the font baseline: the dot rendered 1.5 px below the
    button's middle, the square 1 px, and the indicator jumped between states
    because the two glyphs have different heights.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    button = overlay._record_button

    boxes: list[tuple[float, int, int]] = []
    for state in ("Idle", "Listening"):
        overlay.set_state(state, "detail")
        app.processEvents()
        image = QtGui.QImage(button.size(), QtGui.QImage.Format_ARGB32)
        image.fill(QtCore.Qt.transparent)
        button.render(image)
        points = [
            QtCore.QPoint(x, y)
            for y in range(image.height())
            for x in range(image.width())
            if image.pixelColor(x, y) == button._COLOR
        ]

        assert points, state
        ys = [point.y() for point in points]
        xs = [point.x() for point in points]
        boxes.append(((min(ys) + max(ys)) / 2, max(ys) - min(ys), max(xs) - min(xs)))

    # Vertically centred in both states...
    assert boxes[0][0] == (button.height() - 1) / 2
    assert boxes[1][0] == (button.height() - 1) / 2
    # ...and the same size, so the state swap cannot resize the indicator.
    assert boxes[0][1] == boxes[1][1]
    assert boxes[0][2] == boxes[1][2]
    overlay.hide()


_HYPERX = "Microphone (HyperX QuadCast S)"
_HEADSET = "Headset Microphone (Oculus Virtual Audio Device)"
_MIC_ENTRIES = (
    (f"System default: {_HYPERX}", ""),
    (_HYPERX, _HYPERX),
    (_HEADSET, _HEADSET),
)


def _microphone_action(overlay: OverlayUI, label: str) -> QtGui.QAction:
    return next(
        action
        for action in overlay._microphone_menu.actions()
        if action.text() == label
    )


def test_the_microphone_button_names_the_device_and_switches_it():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    emitted: list[str] = []
    overlay.microphone_changed.connect(emitted.append)

    overlay.set_microphone_options(_MIC_ENTRIES, "", _HYPERX)

    button = overlay._microphone_button
    assert button.full_caption() == "Mic: Default · HyperX QuadCast S"
    assert _HYPERX in button.toolTip()
    assert _microphone_action(overlay, f"System default: {_HYPERX}").isChecked()
    # The system default stands apart from the devices.
    assert overlay._microphone_menu.actions()[1].isSeparator()

    _microphone_action(overlay, _HEADSET).trigger()

    assert emitted == [_HEADSET]
    assert button.full_caption() == "Mic: Oculus Virtual Audio Device"
    assert _microphone_action(overlay, _HEADSET).isChecked()


def test_a_missing_microphone_keeps_its_mark_on_the_caption():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_microphone_options(
        (*_MIC_ENTRIES[:1], ("USB Mic (Yeti) (not connected)", "USB Mic (Yeti)")),
        "USB Mic (Yeti)",
        _HYPERX,
    )

    assert overlay._microphone_button.full_caption() == "Mic: Yeti (not connected)"


def test_a_role_is_kept_on_the_caption_when_dropping_it_would_be_ambiguous():
    """Realtek lists one device under several roles; without the role all
    of them read "Mic: Realtek HD Audio"."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    mic = "Microphone (Realtek HD Audio)"
    mix = "Stereo Mix (Realtek HD Audio)"
    entries = ((f"System default: {mic}", ""), (mic, mic), (mix, mix))

    overlay.set_microphone_options(entries, mix, mic)
    assert overlay._microphone_button.full_caption() == f"Mic: {mix}"

    overlay.set_microphone_options(entries, "", mic)
    assert overlay._microphone_button.full_caption() == f"Mic: Default · {mic}"


def test_the_device_part_is_the_group_the_name_ends_with():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    for name, caption in (
        ("Headset (Oculus) (Rift)", "Mic: Rift"),
        ("Microphone (Realtek(R) Audio)", "Mic: Realtek(R) Audio"),
        ("USB Microphone", "Mic: USB Microphone"),
        ("Broken (name", "Mic: Broken (name"),
    ):
        overlay.set_microphone_options(((name, name),), name, "")
        assert overlay._microphone_button.full_caption() == caption, name


def test_an_elided_caption_keeps_its_not_connected_mark():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    name = "Microphone (" + "Very Long Device Name " * 6 + ")"
    overlay.set_microphone_options(((f"{name} (not connected)", name),), name, "")
    app.processEvents()

    text = overlay._microphone_button.text()
    assert "…" in text
    assert text.endswith(" (not connected)")
    overlay.hide()


def test_the_microphone_cannot_be_switched_while_listening():
    """The running capture keeps its device, so a pick would describe a
    recording it does not apply to; once the capture has ended (Processing)
    a switch is for the next recording and allowed."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    emitted: list[str] = []
    overlay.microphone_changed.connect(emitted.append)
    overlay.set_microphone_options(_MIC_ENTRIES, "", _HYPERX)

    overlay.set_state("Listening", "Speak now.")
    overlay._select_microphone(_HEADSET)

    assert overlay._microphone_button.isEnabled() is False
    assert "after this recording" in overlay._microphone_button.toolTip()
    assert emitted == []

    overlay.set_state("Processing", "Transcribing audio...")
    assert overlay._microphone_button.isEnabled() is True
    overlay._select_microphone(_HEADSET)
    assert emitted == [_HEADSET]


def test_the_microphone_menu_asks_for_todays_devices_before_it_opens(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_microphone_options(_MIC_ENTRIES[:2], "", _HYPERX)
    listed_at_popup: list[list[str]] = []
    monkeypatch.setattr(
        overlay._microphone_menu,
        "popup",
        lambda _pos: listed_at_popup.append(
            [action.text() for action in overlay._microphone_menu.actions()]
        ),
    )
    overlay.microphone_menu_requested.connect(
        lambda: overlay.set_microphone_options(_MIC_ENTRIES, "", _HYPERX)
    )

    overlay._microphone_button.click()

    assert listed_at_popup and _HEADSET in listed_at_popup[0]


@pytest.mark.parametrize("which", ["microphone", "language"])
def test_a_menu_is_not_rebuilt_while_it_is_open(which):
    """`QMenu.clear()` deletes the actions under an open popup, and one the
    user has already chosen but whose `triggered` has not run yet. A device
    refresh or a settings load answers with fresh options at any moment, so
    the rebuild waits until the popup hides."""
    from shiboken6 import isValid

    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    if which == "microphone":
        menu = overlay._microphone_menu

        def update(count: int) -> None:
            overlay.set_microphone_options(_MIC_ENTRIES[:count], "", _HYPERX)

        sizes = (2, 3)
    else:
        menu = overlay._language_menu

        def update(count: int) -> None:
            overlay.set_language_options(("auto", "en", "de")[:count], "auto")

        sizes = (1, 3)
    update(sizes[0])
    shown = [action.text() for action in menu.actions()]
    overlay.show()
    menu.popup(QtCore.QPoint(0, 0))
    QtTest.QTest.qWait(30)
    assert menu.isVisible()
    open_actions = list(menu.actions())

    update(sizes[1])

    assert all(isValid(action) for action in open_actions), "rebuilt while open"
    assert [action.text() for action in menu.actions()] == shown

    menu.hide()
    QtTest.QTest.qWait(30)
    assert len([a for a in menu.actions() if not a.isSeparator()]) == sizes[1]
    overlay.hide()


def test_the_footer_microphone_button_elides_and_moves_nothing():
    """Variant B of the UX review: the button takes what the 96 px slider
    and its value leave, so a long device name elides instead of widening
    the overlay or moving the status text, and the footer never decides the
    overlay's width."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_microphone_options(_MIC_ENTRIES[:1], "", "")
    overlay.show()
    app.processEvents()
    size = overlay.size()
    state_rect = overlay._state_label.geometry()
    footer = overlay._footer_widget

    overlay.set_microphone_options(
        (*_MIC_ENTRIES, ("A" * 120, "A" * 120)), "A" * 120, _HYPERX
    )
    app.processEvents()

    button = overlay._microphone_button
    assert overlay.size() == size
    assert overlay._state_label.geometry() == state_rect
    assert button.text().endswith("…")
    assert button.full_caption() == "Mic: " + "A" * 120
    assert button.geometry().right() < overlay._opacity_slider.geometry().left()
    assert footer.sizeHint().width() < overlay._controls_widget.sizeHint().width()
    assert button.height() == overlay._language_button.height()
    overlay.hide()


def test_overlay_language_button_shows_fixed_auto_as_disabled():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_language_options(("auto",), "de")

    assert overlay._language_button.text() == "Lang: Auto"
    assert overlay._language_button.isEnabled() is False
    assert "fixed to Auto" in overlay._language_button.toolTip()

    overlay.set_state("Listening", "Recording...")

    assert overlay._language_button.isEnabled() is False


@pytest.mark.parametrize("state", ["Idle", "Listening", "Processing", "Done", "Error"])
def test_overlay_language_can_be_changed_in_every_state(state):
    """The lock stayed from the day the selector reset the cached runtime
    (July 2026). A language is now a per-request parameter and every job keeps
    the one it was made under, so a pick while a transcription runs -- the
    moment the owner needs it, between two recordings -- is safe, and the
    button said "after the current operation finishes" for as long as a
    queue had work."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    emitted: list[str] = []
    overlay.language_changed.connect(emitted.append)
    overlay.set_language_options(("auto", "de", "en"), "en")
    overlay.set_state(state, "work in progress")

    assert overlay._language_button.isEnabled() is True
    overlay._select_language("de")

    assert emitted == ["de"]
    assert overlay._language_mode == "de"


def _listening_in(overlay: OverlayUI, mode: str) -> None:
    """A recording that starts while *mode* is selected."""
    overlay.set_language_options(("auto", "de", "en"), mode)
    overlay.set_state("Listening", "Speak now.")


def test_a_pick_during_a_recording_is_labelled_as_for_the_next_one():
    """The recording in progress keeps the language it started under (the
    controller's snapshot); the button must not suggest otherwise."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _listening_in(overlay, "en")
    assert overlay._language_button.text() == "Lang: English"

    overlay._select_language("de")

    assert overlay._language_button.text() == "Next: German"
    tooltip = overlay._language_button.toolTip()
    assert "This recording is made in English" in tooltip
    assert "German applies from the next recording" in tooltip

    overlay._select_language("en")

    assert overlay._language_button.text() == "Lang: English"
    assert "This recording" not in overlay._language_button.toolTip()


def test_the_next_label_ends_with_the_recording_and_not_before():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _listening_in(overlay, "en")
    overlay._select_language("de")
    assert overlay._language_button.text() == "Next: German"

    # Stop: the transcription is a job of its own, named in the queue by its
    # language. The button is the selection again.
    overlay.set_state("Processing", "Transcribing audio...")

    assert overlay._language_button.text() == "Lang: German"

    # A second recording starts under the selection that stands now.
    overlay.set_state("Listening", "Speak now.")
    assert overlay._language_button.text() == "Lang: German"
    overlay._select_language("en")
    assert overlay._language_button.text() == "Next: English"


def test_repainting_listening_keeps_the_language_the_recording_began_in():
    """Streaming repaints Listening with every live-text update."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _listening_in(overlay, "en")
    overlay._select_language("de")

    overlay.set_state("Listening", "Live: hello")
    overlay.set_state("Listening", "Live: hello there")

    assert overlay._language_button.text() == "Next: German"


def test_new_language_options_keep_the_label_of_the_recording_in_progress():
    """A settings save re-sends the options mid-recording."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _listening_in(overlay, "en")

    overlay.set_language_options(("auto", "de", "en"), "de")

    assert overlay._language_button.text() == "Next: German"


@pytest.mark.pixel_exact
def test_naming_the_next_language_moves_nothing_on_the_overlay():
    """The caption changes from "Lang:" to "Next:" while the user is looking
    at the button: the button, the row it sits in and the overlay keep their
    size and place (the button is pinned at the widest caption of both)."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_language_options(("auto", "de", "en", "lb"), "lb")
    overlay.set_state("Listening", "Speak now.")
    overlay.show()
    app.processEvents()

    def boxes() -> dict[str, tuple[int, int, int, int]]:
        found = {"overlay": overlay.geometry().getRect()}
        for name in dir(overlay):
            widget = getattr(overlay, name, None)
            if isinstance(widget, QtWidgets.QAbstractButton | QtWidgets.QLabel):
                point = widget.mapTo(overlay, QtCore.QPoint(0, 0))
                found[name] = (point.x(), point.y(), widget.width(), widget.height())
        return found

    before = boxes()
    overlay._select_language("de")
    app.processEvents()
    named = boxes()
    overlay._select_language("lb")
    app.processEvents()
    after = boxes()
    overlay.hide()

    assert overlay._language_button.text() == "Lang: Luxembourgish"
    assert named == before, "the caption change moved or resized something"
    assert after == before


def test_the_language_button_is_wide_enough_for_either_caption():
    """ "Next:" and "Lang:" are not the same width in a proportional font."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    button = overlay._language_button
    metrics = button.fontMetrics()
    for label in overlay_ui_module.LANGUAGE_MODE_LABELS.values():
        for prefix in ("Lang", "Next"):
            need = metrics.horizontalAdvance(f"{prefix}: {label}")
            assert button.width() >= need + overlay_ui_module._LANGUAGE_BUTTON_CHROME_PX


@pytest.mark.pixel_exact
def test_dragging_claims_the_manual_position_on_the_first_movement(monkeypatch):
    """A drag must own the position immediately, not only on mouse release.

    Startup keeps updating the overlay (preload progress, "Model loaded",
    the idle status), and each of those repositions a not-yet-manual overlay
    back to its configured corner. With the claim deferred to the release,
    the window jumped out from under the cursor mid-drag.
    """
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1920, 1080))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.move_to_corner("top-right", screen=screen)
    assert overlay._manual_positioned is False

    overlay._drag_active = True
    overlay._drag_offset = QtCore.QPoint(0, 0)
    overlay.mouseMoveEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove,
            QtCore.QPointF(400.0, 300.0),
            QtCore.QPointF(400.0, 300.0),
            QtCore.Qt.LeftButton,
            QtCore.Qt.LeftButton,
            QtCore.Qt.NoModifier,
        )
    )

    assert overlay._manual_positioned is True
    assert overlay.pos() == QtCore.QPoint(400, 300)


@pytest.mark.pixel_exact
def test_startup_updates_do_not_move_an_overlay_being_dragged(monkeypatch):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1920, 1080))
    monkeypatch.setattr(overlay, "_current_screen", lambda: screen)
    overlay.move_to_corner("top-right", screen=screen)
    dragged = QtCore.QPoint(300, 400)
    overlay.move(dragged)
    overlay._drag_active = True

    # A startup overlay update runs this while the button is still held.
    overlay._reposition_within_current_screen()

    assert overlay.pos() == dragged


@pytest.mark.pixel_exact
def test_compact_states_never_clip_their_detail_text():
    """Idle/Listening/Processing used to pin the detail area to the minimum
    height, which silently clipped anything longer than two lines. The startup
    hotkey notice — the text that explains a fallback binding — was exactly
    such a case, and could only be read by scrolling a two-line box."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()

    long_notice = (
        "Hotkey: Ctrl+Alt+F9 - 'Ctrl+Alt+Space' is used by another program; "
        "taken back automatically once it is free. | Cancel: Ctrl+Alt+F12 | "
        "Overlay: Ctrl+Alt+F11 | Re-paste: Ctrl+Alt+F10"
    )
    try:
        for state in ("Idle", "Listening", "Processing"):
            overlay.set_state(state, long_notice)
            app.processEvents()
            needed = overlay._detail_label.sizeHint().height()
            shown = overlay._detail_scroll.height()
            assert needed <= shown, (
                f"{state}: detail clipped, needs {needed}px but shows {shown}px"
            )
    finally:
        overlay.close()


@pytest.mark.pixel_exact
def test_a_short_compact_status_keeps_the_compact_size():
    """Growing to fit must not make the ordinary idle overlay bigger."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    try:
        overlay.set_state("Idle", "Idle")
        app.processEvents()
        short_height = overlay.height()

        overlay.set_state("Idle", "Hotkey: Ctrl+Alt+Space")
        app.processEvents()
        assert overlay.height() == short_height
    finally:
        overlay.close()


@pytest.mark.pixel_exact
def test_the_compact_baseline_never_absorbs_the_grow_to_fit_overflow(monkeypatch):
    """The baseline must be the structural height, at every font size.

    Compact states grow to fit. If the baseline is *measured* after any
    state has been applied, whatever that state needed beyond
    OVERLAY_DETAIL_MIN_HEIGHT is baked in -- and the height update then adds
    the same overflow again, so every compact state renders too tall.
    Measuring a deliberately short line only moves the threshold: the
    minimum is a fixed 42 px, so at the larger sizes Windows offers under
    Accessibility > Text size even "Ready." overflows it.

    Two independent checks, because either alone can pass while the bug
    stands: the baseline must equal the structural height (no absorption),
    and it must not depend on how long the initial detail happens to be.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original_font = QtGui.QFont(app.font())
    long_detail = (
        "Hotkey: Ctrl+Alt+F9 - Ctrl+Alt+Space is used by another program; "
        "taken back automatically once it is free. | Cancel: Ctrl+Alt+F12 | "
        "Overlay: Ctrl+Alt+F11 | Re-paste: Ctrl+Alt+F10"
    )

    def _build(initial_detail, point_size):
        font = QtGui.QFont(original_font)
        font.setPointSize(point_size)
        app.setFont(font)
        monkeypatch.setattr(overlay_ui_module, "OVERLAY_INITIAL_DETAIL", initial_detail)
        overlay = OverlayUI()
        overlay.show()
        app.processEvents()
        return overlay

    try:
        # 24 pt matters: below it even a long first line happens to fit, so
        # a test that stops at 16 pt passes while the defect is present.
        for point_size in (9, 12, 16, 20, 24):
            for initial_detail in ("Ready.", long_detail):
                overlay = _build(initial_detail, point_size)
                try:
                    baseline = overlay._initial_compact_size.height()
                    structural = overlay._compact_window_height()
                    assert baseline == structural, (
                        f"{point_size}pt: the baseline is {baseline}px "
                        f"against a {structural}px structural height, so it "
                        "absorbed the first line's overflow"
                    )
                finally:
                    overlay.close()
    finally:
        app.setFont(original_font)


def test_the_no_action_error_state_shows_neither_retry_nor_insert():
    """ "No action" needs its own value; None is not it.

    The slot treats anything that is not Insert as Retry, so passing None gave
    the user a Retry button on a transcript that had already been inserted --
    and Retry re-transcribes the last *failed* recording, which may be an
    entirely different one, pasting it on top of what is already there.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    try:
        overlay.set_state(
            "Error",
            "Inserted, but the clipboard could not be restored.",
            error_action=OVERLAY_ERROR_ACTION_NONE,
        )
        app.processEvents()
        assert overlay._retry_button.isHidden(), "Retry would re-transcribe"
        assert overlay._insert_button.isHidden(), "Insert would paste it twice"

        # The other two error shapes still offer their action.
        overlay.set_state("Error", "boom", error_action=OVERLAY_ERROR_ACTION_INSERT)
        app.processEvents()
        assert not overlay._insert_button.isHidden()

        overlay.set_state("Error", "boom")
        app.processEvents()
        assert not overlay._retry_button.isHidden()
    finally:
        overlay.close()


def _painted_text_span(label: QtWidgets.QLabel) -> tuple[int, int]:
    """Bounding x-range of the label's rendered glyphs, in label coordinates.

    `DrawChildren` alone, because `render()`'s default flags include
    `DrawWindowBackground`, which fills the whole region with an opaque
    palette brush. With the default flags every pixel passes the alpha test
    and this returns `(0, width - 1)` for any content -- so it would measure
    the label's rectangle, not its text, and could not tell a centred label
    from a left-aligned one (measured: both `(0, 111)`).
    """
    image = QtGui.QImage(label.size(), QtGui.QImage.Format_ARGB32)
    image.fill(QtCore.Qt.transparent)
    label.render(
        image,
        QtCore.QPoint(),
        QtGui.QRegion(),
        QtWidgets.QWidget.RenderFlags(QtWidgets.QWidget.DrawChildren),
    )
    xs = [
        x
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y).alpha() > 24
    ]
    assert xs, f"the state label painted nothing for {label.text()!r}"
    assert len(xs) < image.width() * image.height(), (
        "every pixel is opaque, so this is measuring the label rectangle "
        "rather than its glyphs"
    )
    return min(xs), max(xs)


def _painted_status_centre(overlay: OverlayUI) -> float:
    """Centre x of the painted status text, in overlay coordinates."""
    label = overlay._state_label
    left, right = _painted_text_span(label)
    origin = label.mapTo(overlay, QtCore.QPoint(0, 0)).x()
    # Pixel indices [left, right] cover the continuous span [left, right + 1).
    return origin + (left + right + 1) / 2.0


def _overlay_centre(overlay: OverlayUI) -> float:
    container = overlay._container
    origin = container.mapTo(overlay, QtCore.QPoint(0, 0)).x()
    return origin + container.width() / 2.0


def _state_label_box(overlay: OverlayUI) -> tuple[int, int, int, int]:
    label = overlay._state_label
    origin = label.mapTo(overlay, QtCore.QPoint(0, 0))
    return (origin.x(), origin.y(), label.width(), label.height())


@pytest.mark.pixel_exact
def test_the_status_text_is_centred_on_the_overlay_in_every_state():
    """The status word sits on the overlay's centre line, and never moves.

    The header is [Record][Pinned] <state label> [Clear][Copy] and the label
    is its only stretching item, so Qt hands it the span the four fixed-width
    buttons leave over and ``AlignCenter`` centres the text in *that span*.
    While the two button groups differed -- 78 + 6 + 74 = 158 px on the left
    against 64 + 6 + 64 = 134 px on the right -- that span's midpoint was
    12 px right of the header's, so every status word rendered 12 px off
    centre (7 px before the 78 px Record button replaced the 68 px History
    button as the first item).
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_language_options(("auto", "de", "en"), "de")
    overlay.show()
    app.processEvents()
    record = overlay._record_button
    hover = QtGui.QEnterEvent(
        QtCore.QPointF(record.rect().center()),
        QtCore.QPointF(record.rect().center()),
        QtCore.QPointF(record.mapToGlobal(record.rect().center())),
    )

    cases = [
        ("Idle", lambda: overlay.set_state("Idle", OVERLAY_INITIAL_DETAIL)),
        ("Listening", lambda: overlay.set_state("Listening", "Speak now.")),
        ("Processing", lambda: overlay.set_state("Processing", "Transcribing...")),
        ("Done, short", lambda: overlay.set_state("Done", "short result")),
        ("Done, long", lambda: overlay.set_state("Done", "transcribed word " * 60)),
        ("Error, retry", lambda: overlay.set_state("Error", "Transcription failed.")),
        (
            "Error, insert",
            lambda: overlay.set_state(
                "Error",
                "Insertion failed.",
                error_action=OVERLAY_ERROR_ACTION_INSERT,
                copy_text="the transcript",
            ),
        ),
        (
            "Error, no action",
            lambda: overlay.set_state(
                "Error",
                "Nothing to retry.",
                error_action=OVERLAY_ERROR_ACTION_NONE,
            ),
        ),
        (
            "Not inserted",
            lambda: overlay.set_state(
                "Error",
                "Insertion failed.",
                error_action=OVERLAY_ERROR_ACTION_INSERT,
                copy_text="the transcript",
                warning=OVERLAY_WARNING_NOT_INSERTED,
            ),
        ),
        (
            "Check window",
            lambda: overlay.set_state(
                "Error",
                "Possibly inserted already.",
                error_action=OVERLAY_ERROR_ACTION_NONE,
                copy_text="the transcript",
                warning=OVERLAY_WARNING_CHECK_WINDOW,
            ),
        ),
        ("Copy shows feedback", lambda: overlay._set_copy_button_feedback(True)),
        ("Copy feedback cleared", overlay._reset_copy_button_feedback),
        ("Record hovered", lambda: QtWidgets.QApplication.sendEvent(record, hover)),
        ("Record pressed", lambda: record.setDown(True)),
        ("Record released", lambda: record.setDown(False)),
        (
            "Queue shown",
            lambda: overlay.set_transcription_queue(
                [(index, f"recording-{index}.wav") for index in range(3)]
            ),
        ),
        ("Queue cleared", lambda: overlay.set_transcription_queue([])),
        (
            "Language fixed to Auto",
            lambda: overlay.set_language_options(("auto",), "auto"),
        ),
        ("Floating", lambda: overlay.set_always_on_top(False)),
        ("Pinned", lambda: overlay.set_always_on_top(True)),
    ]

    boxes: dict[str, tuple[int, int, int, int]] = {}
    try:
        for name, apply_case in cases:
            apply_case()
            app.processEvents()
            boxes[name] = _state_label_box(overlay)
            painted_centre = _painted_status_centre(overlay)
            overlay_centre = _overlay_centre(overlay)
            box = boxes[name]
            label_centre = box[0] + box[2] / 2.0

            # AlignCenter is assumed elsewhere; assert it instead.
            assert abs(painted_centre - label_centre) <= 1.0, (
                f"{name}: AlignCenter should paint the text centre on the "
                f"label's own centre {label_centre}, measured {painted_centre}"
            )
            assert abs(painted_centre - overlay_centre) <= 1.0, (
                f"{name}: the status text centre is {painted_centre}, which is "
                f"{painted_centre - overlay_centre:+.1f} px off the overlay's "
                f"centre line at {overlay_centre}"
            )

        # Nothing may jump: the label keeps one rectangle across every state,
        # button swap, hover, press, queue change and pin mode above.
        assert len(set(boxes.values())) == 1, (
            "the status label moved between states: "
            + ", ".join(f"{name}={box}" for name, box in boxes.items())
        )
    finally:
        overlay.close()


def test_the_header_button_groups_stay_equally_wide():
    """Equal flanks are the mechanism that centres the status label.

    The label is centred in the span the buttons leave over, so the two groups
    must have identical total widths; any difference moves the status text by
    half of it. ``_balance_header_flanks`` widens the narrower group at
    construction time, and this pins the result so a later width or caption
    change cannot quietly reintroduce the offset.
    """
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    try:
        header = overlay._header_widget
        header.layout().activate()
        spacing = header.layout().spacing()

        left = (
            overlay._record_button.width()
            + spacing
            + overlay._always_on_top_button.width()
        )
        right = overlay._clear_button.width() + spacing + overlay._copy_button.width()
        assert left == right, (
            f"header button groups differ: {left} px left, {right} px right, "
            f"so the status text sits {(left - right) / 2:+.1f} px off centre"
        )

        label = overlay._state_label
        label_left = label.mapTo(header, QtCore.QPoint(0, 0)).x()
        label_right = label_left + label.width()
        assert label_left + label_right == header.width(), (
            f"the label span [{label_left}, {label_right}] is not symmetric "
            f"within the {header.width()} px header"
        )
    finally:
        overlay.close()


def test_balancing_never_pins_a_header_button_under_its_own_caption(caplog):
    """The one failure the centring assertions structurally cannot see.

    `_balance_header_flanks` sizes each group from `minimumWidth()`, which is
    the width `setFixedWidth` pinned. A button that is *not* pinned reports
    the style minimum instead -- near zero -- so the group measures far too
    narrow and the deficit it is widened by is spread evenly over its members:
    the unpinned one then lands below the width its caption needs. The two
    flanks still come out equal, so both the centring and the no-jump
    assertions still pass while the caption is clipped.

    It takes a group of two to see it, which is the real header's shape: with
    one button per group the same wrong number appears in the group width and
    in the deficit and cancels out. Asserting the precondition afterwards
    cannot catch it either -- the balancing itself calls `setFixedWidth`, so
    by then every button looks pinned.

    The caption measured must be the *widest the button can ever show*, not
    the one it happens to carry at construction: the real pin button is still
    empty at that point and Copy still says "Copy", so a `sizeHint()` taken
    then would be far too small for "Floating" and "Copied".
    """
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    pinned = QtWidgets.QPushButton("Pinned")
    pinned.setFixedWidth(64)
    # Empty at measuring time, exactly like the real pin button.
    unpinned = QtWidgets.QPushButton("")
    captions = ("short", "A rather long caption")
    unpinned.setText(captions[-1])
    natural = unpinned.sizeHint().width()
    unpinned.setText("")
    assert unpinned.minimumWidth() < natural, "the stand-in is already pinned"
    # Derived, not hardcoded: the left flank has to be the wider one for the
    # right one to be widened at all, and `natural` moves with the system font.
    wide_left = QtWidgets.QPushButton("Left")
    wide_left.setFixedWidth(64 + 6 + natural + 20)

    with caplog.at_level(logging.WARNING, logger=overlay_ui_module.__name__):
        OverlayUI._balance_header_flanks(
            6, ((wide_left, ("Left",)),), ((pinned, ("Pinned",)), (unpinned, captions))
        )

    assert unpinned.minimumWidth() >= natural, (
        f"the widest caption needs {natural} px but the button was pinned to "
        f"{unpinned.minimumWidth()} px"
    )
    # The caption is restored, not left on whichever one measured widest.
    assert unpinned.text() == ""
    # The flanks are still equal -- which is exactly why nothing else catches
    # a clipped caption here.
    assert wide_left.minimumWidth() == (
        pinned.minimumWidth() + 6 + unpinned.minimumWidth()
    )
    assert "not fixed-width" in caplog.text
    # The warning has to name something: `button.text()` is empty here, which
    # is the very case that made the old message useless.
    assert "A rather long caption" in caplog.text


def test_every_runtime_caption_is_in_the_tuple_that_sizes_its_button():
    """The balancing sizes an unpinned button from these tuples.

    A caption a button can actually show but the tuple omits would be sized
    for the shorter one and clipped -- and the flanks would still come out
    equal, so neither the centring nor the no-jump assertion could see it.
    Nothing outside `overlay_ui.py` touches these buttons, so this drives
    every runtime path that sets one.
    """
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    try:
        observed: dict[str, set[str]] = {
            "record": set(),
            "pin": set(),
            "copy": set(),
            "clear": {overlay._clear_button.text()},
        }
        for state in ("Idle", "Listening", "Processing", "Done", "Error"):
            overlay._sync_record_button(state)
            observed["record"].add(overlay._record_button.text())
        for pinned in (False, True, False):
            overlay._always_on_top = pinned
            overlay._sync_always_on_top_button()
            observed["pin"].add(overlay._always_on_top_button.text())
        for copied in (False, True, False):
            overlay._set_copy_button_feedback(copied)
            observed["copy"].add(overlay._copy_button.text())

        declared = {
            "record": set(overlay_ui_module.RECORD_BUTTON_CAPTIONS),
            "pin": set(overlay_ui_module.PIN_BUTTON_CAPTIONS),
            "copy": set(overlay_ui_module.COPY_BUTTON_CAPTIONS),
            "clear": {overlay_ui_module.CLEAR_BUTTON_TEXT},
        }
        for name, captions in observed.items():
            assert captions <= declared[name], (
                f"the {name} button shows {sorted(captions - declared[name])}, "
                "which the tuple that sizes it does not list"
            )
            assert captions, f"no caption was observed for the {name} button"
    finally:
        overlay.close()


def _queue_rows(overlay):
    layout = overlay._queue_rows_layout
    return [layout.itemAt(i).widget() for i in range(layout.count())]


def test_queue_rows_are_measured_in_the_pass_that_adds_them():
    """A queue update must not paint one frame with the rows collapsed.

    Qt shows a widget added to an already-visible parent only once the event
    loop delivers its ShowToParent event, and a hidden widget's layout item
    reports itself empty -- so the whole synchronous geometry pass ran against
    a rows layout of height 0. Measured before the fix: 0 px synchronously
    against 42 and 64 px one turn later, with the window still at its previous
    height. Inside `batched_update` that is a guaranteed bad frame rather than
    a stale number, because the batch repaints synchronously.

    Only the very first render escaped it, because `setVisible(True)` on the
    panel shows its children with it -- which is why this drives three updates
    and checks the second and third.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    try:
        for count in (1, 2, 3):
            entries = [(i, f"job {i}") for i in range(count)]
            overlay.set_transcription_queue(entries)
            synchronous_rows = overlay._queue_rows_layout.sizeHint().height()
            synchronous_height = overlay.height()
            app.processEvents()

            assert synchronous_rows > 0, (
                f"{count} rows measured as {synchronous_rows} px before the "
                "event loop drained"
            )
            assert synchronous_rows == overlay._queue_rows_layout.sizeHint().height()
            assert synchronous_height == overlay.height(), (
                f"{count} rows: the window resized again after the event loop "
                f"({synchronous_height} -> {overlay.height()})"
            )
    finally:
        overlay.close()
        overlay.deleteLater()


def test_an_unchanged_queue_is_not_rebuilt():
    """Rebuilding identical rows scrolls the panel back to the top.

    It also destroys the Cancel button under the cursor, so a press whose
    release lands after the rebuild produces no click and the cancel is
    silently lost. The controller re-renders the queue on several unrelated
    events, so an unchanged payload is common.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    try:
        entries = [(i, f"#{i}/40 job {i}") for i in range(40)]
        overlay.set_transcription_queue(entries)
        app.processEvents()
        scroll_bar = overlay._queue_scroll.verticalScrollBar()
        scroll_bar.setValue(scroll_bar.maximum())
        app.processEvents()
        parked = scroll_bar.value()
        assert parked > 0, "the queue did not scroll, so this proves nothing"
        before = _queue_rows(overlay)

        overlay.set_transcription_queue(list(entries))
        app.processEvents()

        assert _queue_rows(overlay) == before, "identical rows were rebuilt"
        assert scroll_bar.value() == parked
    finally:
        overlay.close()
        overlay.deleteLater()


def test_a_changed_queue_keeps_the_place_the_user_scrolled_to():
    """A finished job rewrites every rank label, which is a real change.

    Without restoring the position the user is yanked to the top of the list
    exactly when they were reaching for an older job's Cancel.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    app.processEvents()
    try:
        overlay.set_transcription_queue([(i, f"#{i}/40 job {i}") for i in range(40)])
        app.processEvents()
        scroll_bar = overlay._queue_scroll.verticalScrollBar()
        scroll_bar.setValue(scroll_bar.maximum())
        app.processEvents()
        parked = scroll_bar.value()
        assert parked > 0, "the queue did not scroll, so this proves nothing"
        before = _queue_rows(overlay)

        overlay.set_transcription_queue([(i, f"#{i}/39 job {i}") for i in range(1, 40)])
        app.processEvents()

        assert _queue_rows(overlay) == before[1:]
        assert scroll_bar.value() > 0, (
            f"the panel jumped back to the top ({scroll_bar.value()} of "
            f"{scroll_bar.maximum()}); it was parked at {parked}"
        )
    finally:
        overlay.close()
        overlay.deleteLater()


@pytest.mark.parametrize(
    ("label", "state", "detail", "expect_compact"),
    [
        ("a finished transcript", "Done", "word " * 200, False),
        ("an error with its reason", "Error", "The paste failed. " * 30, False),
        ("an idle overlay", "Idle", "Ready.", True),
        ("a finished but empty result", "Done", "   ", True),
    ],
)
def test_the_compact_policy_never_shrinks_around_a_result(
    label, state, detail, expect_compact
):
    """The rule the settings-save and clear-text paths were missing.

    `ensure_compact_size` pins the detail area to the compact cap, so applying
    it to a `Done` truncates the transcript -- scrolled to the top, so the end
    of the dictation is what disappears -- and leaves `_compact_mode` True, in
    which every later reveal keeps the overlay small.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    overlay.set_state(state, detail)
    app.processEvents()
    height_before = overlay.height()
    detail_before = overlay._detail_scroll.height()

    overlay.ensure_compact_size_unless_showing_a_result()
    app.processEvents()

    try:
        assert overlay._compact_mode is expect_compact, label
        if not expect_compact:
            assert overlay.height() == height_before, (
                f"{label}: the window shrank from {height_before} to {overlay.height()}"
            )
            assert overlay._detail_scroll.height() == detail_before, label
            assert overlay._detail_scroll.verticalScrollBar().maximum() == 0, (
                f"{label}: part of the text is now scrolled out of view"
            )
    finally:
        overlay.close()
        overlay.deleteLater()


def test_clearing_the_detail_does_not_shrink_a_result_that_arrives_first():
    """`clear_detail_text` defers a second compact by one event-loop turn.

    A queued transcription delivering inside that turn puts a transcript on
    screen, and the unconditional `ensure_compact_size` then shrank the box
    around it while the state label still read `Done`.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.show()
    overlay.set_state("Done", "an earlier transcript")
    app.processEvents()

    overlay.clear_detail_text()
    # The queued result lands before the deferred compact fires.
    overlay.set_state("Done", "word " * 200)
    height_with_result = overlay.height()
    app.processEvents()

    try:
        assert overlay._compact_mode is False, (
            "the deferred compact fired over a transcript that arrived after it"
        )
        assert overlay.height() == height_with_result, (
            f"the window shrank from {height_with_result} to {overlay.height()}"
        )
    finally:
        overlay.close()
        overlay.deleteLater()


def test_the_copy_button_is_not_repolished_on_every_state_change():
    """Streaming calls `set_state` about three times a second.

    `set_state` resets the copy feedback, and the private helper had no
    equality guard, so every partial forced a full stylesheet re-resolution
    and repaint of a button whose appearance had not changed. The shared
    `ui_feedback.set_button_feedback_state` opens with exactly this check.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_state("Done", "a transcript")
    app.processEvents()

    calls = []
    original = overlay._copy_button.setProperty

    def spy(name, value):
        calls.append((name, value))
        return original(name, value)

    overlay._copy_button.setProperty = spy
    try:
        for index in range(5):
            overlay.set_state("Listening", f"partial {index}")

        assert calls == [], f"the button was re-polished {len(calls)} times"
        assert overlay._copy_button.text() == "Copy"

        overlay._set_copy_button_feedback(True)

        assert calls == [("copied", True)], (
            "a real change must still repolish the button"
        )
        assert overlay._copy_button.text() == "Copied"
    finally:
        overlay._copy_button.setProperty = original
        overlay.close()
        overlay.deleteLater()


_SCALED_BUTTON_CAPTIONS = {
    "_record_button": ("Record", "Stop"),
    "_history_button": ("History",),
    "_always_on_top_button": ("Pinned", "Floating"),
    "_copy_button": ("Copy", "Copied"),
    "_edit_button": ("Edit",),
    "_clear_button": ("Clear",),
    "_reset_pos_button": ("Reset Pos",),
    "_language_button": (
        "Lang: Auto",
        "Lang: Luxembourgish",
        "Next: Auto",
        "Next: Luxembourgish",
    ),
    "_retry_button": ("Retry",),
    "_cancel_button": ("Cancel",),
    "_insert_button": ("Insert",),
}


@pytest.mark.parametrize("point_scale", [1.0, 1.25, 1.5, 2.0])
def test_no_overlay_button_clips_its_caption_at_a_larger_system_font(point_scale):
    """Windows' Accessibility > "Text size" raises the font, not the DPI.

    Qt's device-pixel-ratio scales a pixel constant with the *display* scaling
    and not with that setting, so every pinned button size in `overlay_ui` was
    chosen for 9 pt Segoe UI and simply cut the caption off above it. Measured
    before `_fit_buttons_to_font`: at 11.2 pt Record needed 82 px against its
    pinned 78, at 13.5 pt nine buttons clipped and each was 4 px too short, and
    at 18 pt Record needed 108x34 against 78x24.

    The captions are written out here rather than read from the source, so a
    caption a button can show but nobody sized it for fails this test.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original_font = app.font()
    try:
        scaled = QtGui.QFont(original_font)
        scaled.setPointSizeF(original_font.pointSizeF() * point_scale)
        app.setFont(scaled)
        overlay = OverlayUI()
        try:
            clipped = []
            for name, captions in _SCALED_BUTTON_CAPTIONS.items():
                button = getattr(overlay, name)
                pinned = button.size()
                previous = button.text()
                try:
                    for caption in captions:
                        button.setText(caption)
                        hint = button.sizeHint()
                        if hint.width() > pinned.width():
                            clipped.append(
                                f"{name} {caption!r}: {pinned.width()} px wide, "
                                f"needs {hint.width()} px"
                            )
                        if hint.height() > pinned.height():
                            clipped.append(
                                f"{name} {caption!r}: {pinned.height()} px tall, "
                                f"needs {hint.height()} px"
                            )
                finally:
                    button.setText(previous)
            assert not clipped, f"at {scaled.pointSizeF():.1f} pt: " + "; ".join(
                clipped
            )
        finally:
            overlay.deleteLater()
    finally:
        app.setFont(original_font)


@pytest.mark.parametrize(
    "point_scale",
    [
        # At the shipped font the buttons must keep their shipped size to the
        # pixel, which the offscreen platform's wider glyphs cannot satisfy.
        pytest.param(1.0, marks=pytest.mark.pixel_exact),
        1.25,
        1.5,
        2.0,
    ],
)
def test_the_queue_buttons_do_not_clip_at_a_larger_system_font(point_scale):
    """The queue panel's buttons are pixel constants too, and were missed.

    `_fit_buttons_to_font` runs once in the constructor and covers the eleven
    buttons that exist by then. "Clear queue" is one of them but was not in
    the table, and the per-row Cancel cannot be: rows are built at runtime,
    one per in-flight transcription. Measured before this: at Windows' 150 %
    text size the per-row Cancel was 11 px too narrow and 6 px too short, and
    at 200 % it was 31 px and 14 px -- on the one control that cancels a
    runaway transcription.

    The row button is grown only after the row is in the container: measured
    detached it reports 81x26 at 9 pt against its real 54x18, because outside
    the container it carries the platform's default padding rather than the
    overlay stylesheet's.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original_font = app.font()
    try:
        scaled = QtGui.QFont(original_font)
        scaled.setPointSizeF(original_font.pointSizeF() * point_scale)
        app.setFont(scaled)
        overlay = OverlayUI()
        try:
            overlay.set_transcription_queue([(1, "recording one")])
            row_cancel = overlay._queue_rows_widget.findChild(QtWidgets.QPushButton)
            assert row_cancel is not None
            clear = overlay._queue_clear_button

            clipped = []
            hint = row_cancel.sizeHint()
            if hint.width() > row_cancel.width():
                clipped.append(
                    f"row Cancel: {row_cancel.width()} px wide, needs {hint.width()} px"
                )
            if hint.height() > row_cancel.height():
                clipped.append(
                    f"row Cancel: {row_cancel.height()} px tall, "
                    f"needs {hint.height()} px"
                )
            if clear.sizeHint().height() > clear.height():
                clipped.append(
                    f"Clear queue: {clear.height()} px tall, "
                    f"needs {clear.sizeHint().height()} px"
                )
            assert not clipped, f"at {scaled.pointSizeF():.1f} pt: " + "; ".join(
                clipped
            )
            if point_scale == 1.0:
                # The shipped layout must not move. Growing is only allowed to
                # fix a clip, and the row button is measured after it is in
                # the container for exactly this reason: measured detached it
                # reports 81 px wide at 9 pt, and `max()` would keep that,
                # silently widening every queue row by 23 px at the default
                # font. A clipping check alone cannot see that.
                assert (row_cancel.width(), row_cancel.height()) == (
                    _QUEUE_CANCEL_BUTTON_WIDTH,
                    _QUEUE_CANCEL_BUTTON_HEIGHT,
                )
                assert clear.height() == _QUEUE_CLEAR_BUTTON_HEIGHT
        finally:
            overlay.deleteLater()
    finally:
        app.setFont(original_font)


def test_the_header_flanks_stay_equal_at_a_larger_system_font():
    """Growing the buttons must not move the status text off centre.

    The flanks are balanced from the sizes `_fit_buttons_to_font` sets, so the
    balancing has to run after them -- balancing first and then widening one
    group is exactly the 12 px offset that pass was written to remove.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original_font = app.font()
    try:
        scaled = QtGui.QFont(original_font)
        scaled.setPointSizeF(original_font.pointSizeF() * 1.5)
        app.setFont(scaled)
        overlay = OverlayUI()
        try:
            left = (
                overlay._record_button.width() + overlay._always_on_top_button.width()
            )
            right = overlay._clear_button.width() + overlay._copy_button.width()

            assert left == right, (
                f"the header flanks differ by {left - right} px at "
                f"{scaled.pointSizeF():.1f} pt"
            )
        finally:
            overlay.deleteLater()
    finally:
        app.setFont(original_font)


@pytest.mark.pixel_exact
def test_a_tall_transcript_does_not_keep_a_dragged_overlay_where_it_pushed_it():
    """Growth may push the overlay up so it still fits; shrinking must undo it.

    `_reposition_within_current_screen` clamped `self.pos()`, so the position a
    tall transcript forced became the position every later state started from.
    Measured on a 1392 px screen: an overlay dragged to y=1233 came back from
    its first long result at y=1097 and stayed there for the rest of the
    session, and the loss is whatever the tallest state ever shown costs.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1920, 1080))
    overlay.show()
    app.processEvents()
    overlay._current_screen = lambda: screen

    overlay.set_state("idle", "Idle.")
    app.processEvents()
    compact_height = overlay.height()
    dragged = QtCore.QPoint(200, 1080 - compact_height - 20)
    overlay.set_initial_position(dragged)
    overlay.move(dragged)
    app.processEvents()
    assert overlay.pos() == dragged

    long_text = "Das ist ein langer diktierter Text. " * 30
    for _ in range(3):
        overlay.set_state("done", long_text)
        app.processEvents()
        assert overlay.height() > compact_height, "the transcript did not grow it"
        assert overlay.y() < dragged.y(), "growth has to keep it on the screen"
        assert overlay.y() + overlay.height() <= 1080

        overlay.set_state("idle", "Idle.")
        app.processEvents()
        assert overlay.pos() == dragged, (
            "the overlay kept the position the transcript pushed it to"
        )
    overlay.hide()


@pytest.mark.pixel_exact
def test_a_corner_overlay_still_follows_its_corner_after_growing():
    """The anchor only applies to a dragged overlay; a configured corner is
    still recomputed from the screen every time."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1920, 1080))
    overlay.show()
    app.processEvents()
    overlay._current_screen = lambda: screen
    overlay.move_to_corner("bottom-right", screen=screen)
    app.processEvents()

    overlay.set_state("done", "Das ist ein langer diktierter Text. " * 30)
    app.processEvents()
    grown = overlay.pos()
    bottom = screen.availableGeometry().bottom()
    assert grown.y() + overlay.height() == bottom - OVERLAY_MARGIN_Y

    overlay.set_state("idle", "Idle.")
    app.processEvents()
    assert overlay.y() + overlay.height() == bottom - OVERLAY_MARGIN_Y
    overlay.hide()


@pytest.mark.pixel_exact
def test_an_actually_dragged_overlay_returns_to_where_it_was_dropped():
    """The same property as above, reached the way a user reaches it: press,
    move, release. `set_initial_position` is the controller's entry point, the
    mouse handlers are the user's, and only the second one runs when somebody
    drags the window."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1920, 1080))
    overlay.show()
    app.processEvents()
    overlay._current_screen = lambda: screen
    overlay.set_state("idle", "Idle.")
    app.processEvents()

    dropped = QtCore.QPoint(240, 1080 - overlay.height() - 30)
    grab = QtCore.QPointF(overlay.width() / 2, 4.0)
    overlay.mousePressEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonPress,
            grab,
            overlay.mapToGlobal(grab.toPoint()).toPointF(),
            QtCore.Qt.LeftButton,
            QtCore.Qt.LeftButton,
            QtCore.Qt.NoModifier,
        )
    )
    release_global = QtCore.QPointF(dropped + overlay._drag_offset)
    overlay.mouseMoveEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove,
            grab,
            release_global,
            QtCore.Qt.LeftButton,
            QtCore.Qt.LeftButton,
            QtCore.Qt.NoModifier,
        )
    )
    overlay.mouseReleaseEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonRelease,
            grab,
            release_global,
            QtCore.Qt.LeftButton,
            QtCore.Qt.NoButton,
            QtCore.Qt.NoModifier,
        )
    )
    app.processEvents()
    assert overlay.pos() == dropped

    overlay.set_state("done", "Das ist ein langer diktierter Text. " * 30)
    app.processEvents()
    assert overlay.y() < dropped.y()

    overlay.set_state("idle", "Idle.")
    app.processEvents()
    assert overlay.pos() == dropped, "the drop position was not restored"
    overlay.hide()


@pytest.mark.pixel_exact
def test_a_click_that_never_moves_claims_the_position_it_already_has():
    """`mouseReleaseEvent` is the only handler a click with no movement runs,
    and it has always ended such a click by marking the overlay manually
    positioned. It therefore has to record an anchor as well: leaving the flag
    set with no anchor would send the next resize back to clamping wherever the
    window happened to be. The click itself must still move nothing.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    screen = _FakeScreen(QtCore.QRect(0, 0, 1920, 1080))
    overlay.show()
    app.processEvents()
    overlay._current_screen = lambda: screen
    overlay.set_state("idle", "Idle.")
    resting = QtCore.QPoint(300, 1080 - overlay.height() - 40)
    overlay.move(resting)
    app.processEvents()

    point = QtCore.QPointF(overlay.width() / 2, 4.0)
    global_point = overlay.mapToGlobal(point.toPoint()).toPointF()
    overlay.mousePressEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonPress,
            point,
            global_point,
            QtCore.Qt.LeftButton,
            QtCore.Qt.LeftButton,
            QtCore.Qt.NoModifier,
        )
    )
    overlay.mouseReleaseEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonRelease,
            point,
            global_point,
            QtCore.Qt.LeftButton,
            QtCore.Qt.NoButton,
            QtCore.Qt.NoModifier,
        )
    )
    app.processEvents()

    assert overlay.pos() == resting, "a click must not move the overlay"
    assert overlay._manual_positioned is True
    assert overlay._manual_anchor == resting

    overlay.set_state("done", "Das ist ein langer diktierter Text. " * 30)
    app.processEvents()
    overlay.set_state("idle", "Idle.")
    app.processEvents()
    assert overlay.pos() == resting
    overlay.hide()


def test_the_overlay_reports_the_state_it_is_showing():
    """The controller's delayed writers ask before painting over a result.

    `_on_preload_progress_poll` repaints every 600 ms while a model loads and
    has to leave a finished Done or Error alone -- that state carries the
    transcript, or the reason plus the Retry/Insert action that is the only way
    to recover the recording. It reads this property to find out, and the test
    doubles mirror it, so the real one has to be there and has to be right.
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    app.processEvents()

    assert overlay.state == "Idle", "a fresh overlay is idle"
    for state in ("Listening", "Processing", "Done", "Error", "Idle"):
        overlay.set_state(state, f"detail for {state}")
        app.processEvents()
        assert overlay.state == state
    overlay.hide()


def test_overlay_reports_when_its_detail_is_scrolled_or_selected():
    """`set_state` scrolls an Error to the top and drops any selection; a
    writer that repaints the same Error periodically has to ask first."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_state("Error", "reason\n\n" + "wort " * 900)
    assert overlay.detail_is_being_read is False
    scrollbar = overlay._detail_scroll.verticalScrollBar()
    assert scrollbar.maximum() > 0

    scrollbar.setValue(scrollbar.maximum())
    assert overlay.detail_is_being_read is True
    scrollbar.setValue(0)
    assert overlay.detail_is_being_read is False

    overlay._detail_label.setSelection(0, 6)
    assert overlay.detail_is_being_read is True
    overlay.set_state("Error", "another reason")
    assert overlay.detail_is_being_read is False

    # Every other state rests at the bottom.
    overlay.set_state("Done", "wort " * 900)
    assert overlay.detail_is_being_read is False
    overlay._detail_scroll.verticalScrollBar().setValue(0)
    assert overlay.detail_is_being_read is True


def test_overlay_clear_reports_the_text_the_cleared_state_offered():
    """Clear used to write Idle without telling anyone, so a pending Insert
    offer dismissed with it came back on the next status paint. The signal
    carries the cleared state's copy text, which is what the offer is."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    cleared = []
    overlay.detail_cleared.connect(cleared.append)
    overlay.set_state(
        "Error",
        "reason\n\nStill not inserted:\n zweiter teil",
        copy_text=" zweiter teil",
        error_action=OVERLAY_ERROR_ACTION_INSERT,
    )

    overlay._clear_button.click()

    assert cleared == [" zweiter teil"]
    assert overlay.state == "Idle"
    overlay.set_state("Done", "plain transcript")
    overlay._clear_button.click()
    assert cleared == [" zweiter teil", ""]


def test_the_fake_overlay_starts_with_the_real_overlays_detail():
    """`FakeOverlay.detail` answered "" before any paint while the real
    overlay already shows the constructor's text, so a controller test
    comparing the painter's record against the detail could pass on the fake
    and fail on the real widget."""
    from conftest import FakeOverlay

    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    assert FakeOverlay().detail == OverlayUI().detail


_WAVE6_LONG = " ".join(f"wort{i}" for i in range(400))


def _shown_offscreen(overlay):
    from PySide6 import QtCore

    overlay.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
    overlay.show()
    QtWidgets.QApplication.processEvents()


def test_a_done_painted_inside_a_batch_rests_at_the_end_of_its_transcript():
    """`batched_update` defers the geometry to the end of the block, so
    `set_state` scrolled to a stale maximum and the range then changed under
    the value: Qt clamped it to the intermediate maximum and left it there
    when the range grew back. Measured: value 392 against a maximum of 408,
    the transcript's last line hidden, and `detail_is_being_read` True for
    nothing the user had done. The rest position is re-asserted on every
    range change until the user scrolls."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Idle", "short")
    QtWidgets.QApplication.processEvents()

    with overlay.batched_update():
        overlay.set_transcription_queue([])
        overlay.set_state("Done", _WAVE6_LONG)
    QtWidgets.QApplication.processEvents()

    scrollbar = overlay._detail_scroll.verticalScrollBar()
    assert scrollbar.maximum() > 0
    assert scrollbar.value() == scrollbar.maximum()
    assert overlay.detail_is_being_read is False
    overlay.close()


def test_the_detail_keeps_its_rest_through_a_relayout_unless_the_user_scrolled():
    """Queue rows appearing beside a long transcript shrink the detail
    viewport, and the value that relayout left behind (measured: 286 of
    302) was nobody's doing. A position the user chose -- `actionTriggered`
    fires for the wheel, a drag and the keys, never for `setValue` -- is
    kept through the same relayout, and the next paint supersedes it."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Done", _WAVE6_LONG)
    QtWidgets.QApplication.processEvents()
    scrollbar = overlay._detail_scroll.verticalScrollBar()
    assert scrollbar.maximum() > 0
    assert scrollbar.value() == scrollbar.maximum()
    rows = [(1, "job one"), (2, "job two"), (3, "job three")]

    overlay.set_transcription_queue(rows)
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == scrollbar.maximum()
    assert overlay.detail_is_being_read is False
    overlay.set_transcription_queue([])
    QtWidgets.QApplication.processEvents()

    scrollbar.triggerAction(QtWidgets.QAbstractSlider.SliderAction.SliderPageStepSub)
    chosen = scrollbar.value()
    assert chosen < scrollbar.maximum()
    assert overlay.detail_is_being_read is True
    overlay.set_transcription_queue(rows)
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == chosen, "the user's position was not kept"
    assert overlay.detail_is_being_read is True

    overlay.set_transcription_queue([])
    QtWidgets.QApplication.processEvents()
    overlay.set_state("Done", _WAVE6_LONG + " ende")
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == scrollbar.maximum()
    overlay.set_transcription_queue(rows)
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == scrollbar.maximum(), (
        "the paint did not supersede the scroll"
    )
    assert overlay.detail_is_being_read is False
    overlay.close()


def test_scrolling_back_to_the_rest_position_hands_the_hold_back():
    """`_detail_user_scrolled` was a one-way latch: set by the first action,
    cleared only by the next paint. A user who paged up to read and scrolled
    back to the bottom had restored the rest position but disarmed the hold,
    so the next relayout clamped the value exactly as before c012ab0
    (measured: 286 of 302 with the user back at the bottom), and because
    `detail_is_being_read` then answered True the preload poll -- the one
    writer that would have painted -- stayed away for the rest of the
    download."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Done", _WAVE6_LONG)
    QtWidgets.QApplication.processEvents()
    scrollbar = overlay._detail_scroll.verticalScrollBar()
    assert scrollbar.maximum() > 0
    rows = [(1, "job one"), (2, "job two"), (3, "job three")]

    scrollbar.triggerAction(QtWidgets.QAbstractSlider.SliderAction.SliderPageStepSub)
    assert overlay.detail_is_being_read is True
    scrollbar.triggerAction(QtWidgets.QAbstractSlider.SliderAction.SliderToMaximum)
    assert scrollbar.value() == scrollbar.maximum()
    assert overlay.detail_is_being_read is False

    overlay.set_transcription_queue(rows)
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == scrollbar.maximum(), "the hold was not handed back"
    assert overlay.detail_is_being_read is False
    overlay.set_transcription_queue([])
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == scrollbar.maximum()
    assert overlay.detail_is_being_read is False
    overlay.close()


def test_the_users_own_position_survives_a_queue_relayout():
    """A position above the intermediate maximum was clamped by the queue
    rows appearing and left there when they went away: a real drag to 312
    of 408 came back at 286. And while the rows were shown the clamp put
    the value onto the rest position, so `detail_is_being_read` answered
    False for a user still reading. The user's value is re-asserted on
    every range change, bounded by the range, and the flag says they chose
    one."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Done", _WAVE6_LONG)
    QtWidgets.QApplication.processEvents()
    scrollbar = overlay._detail_scroll.verticalScrollBar()
    whole = scrollbar.maximum()
    rows = [(1, "job one"), (2, "job two"), (3, "job three")]
    overlay.set_transcription_queue(rows)
    QtWidgets.QApplication.processEvents()
    shrunk = scrollbar.maximum()
    overlay.set_transcription_queue([])
    QtWidgets.QApplication.processEvents()
    assert 0 < shrunk < whole == scrollbar.maximum()

    scrollbar.triggerAction(QtWidgets.QAbstractSlider.SliderAction.SliderSingleStepSub)
    chosen = scrollbar.value()
    assert shrunk < chosen < whole, "one step must land above the shrunk range"
    assert overlay.detail_is_being_read is True

    overlay.set_transcription_queue(rows)
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == scrollbar.maximum(), "as much as the range allows"
    assert overlay.detail_is_being_read is True, "the user is still reading"
    overlay.set_transcription_queue([])
    QtWidgets.QApplication.processEvents()
    assert scrollbar.value() == chosen, "the user's position was not restored"
    assert overlay.detail_is_being_read is True
    overlay.close()


# -- Waiting inserts in the queue panel ----------------------------------------


def _queue_row_parts(overlay):
    rows = []
    for index in range(overlay._queue_rows_layout.count()):
        row = overlay._queue_rows_layout.itemAt(index).widget()
        rows.append(
            (row, row.findChild(QtWidgets.QLabel), row.findChild(QtWidgets.QPushButton))
        )
    return rows


@pytest.mark.parametrize(
    ("token", "kind", "original", "updated"),
    [
        (7, QUEUE_ROW_KIND_TRANSCRIPTION, "#1/2 Oldest · local", "#1 · local"),
        (
            -1,
            QUEUE_ROW_KIND_UNDELIVERED,
            "Not inserted · hello",
            "Not in a text field · hello",
        ),
    ],
)
def test_queue_row_click_survives_another_rows_removal(token, kind, original, updated):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.move_to_corner("top-left")
    requested: list[int] = []
    overlay.queue_cancel_requested.connect(requested.append)
    overlay.set_transcription_queue([(token, original, kind), (8, "Another job", kind)])
    overlay.show()
    app.processEvents()

    (_row, _label, button), *_ = _queue_row_parts(overlay)
    center = button.mapTo(overlay, button.rect().center())
    QtTest.QTest.mousePress(overlay.windowHandle(), QtCore.Qt.LeftButton, pos=center)
    assert button.isDown()

    overlay.set_transcription_queue([(token, updated, kind)])
    app.processEvents()
    [(_row, label, current_button)] = _queue_row_parts(overlay)
    assert label.text() == label.toolTip() == updated
    assert current_button.mapTo(overlay, current_button.rect().center()) == center
    QtTest.QTest.mouseRelease(overlay.windowHandle(), QtCore.Qt.LeftButton, pos=center)
    assert requested == [token]


@pytest.mark.parametrize(
    ("token", "kind", "caption"),
    [
        (8, QUEUE_ROW_KIND_TRANSCRIPTION, "Cancel"),
        (7, QUEUE_ROW_KIND_UNDELIVERED, "Dismiss"),
    ],
)
def test_replacing_a_pressed_queue_row_does_not_activate_the_replacement(
    token, kind, caption
):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.move_to_corner("top-left")
    requested: list[int] = []
    overlay.queue_cancel_requested.connect(requested.append)
    overlay.set_transcription_queue([(7, "#1 · local")])
    overlay.show()
    app.processEvents()

    [(_row, _label, button)] = _queue_row_parts(overlay)
    center = button.mapTo(overlay, button.rect().center())
    QtTest.QTest.mousePress(overlay.windowHandle(), QtCore.Qt.LeftButton, pos=center)
    assert button.isDown()

    # Even with the same token and position, a different kind offers a
    # different action. Release before the removed row's deferred deletion.
    overlay.set_transcription_queue([(token, "Replacement row", kind)])
    [(_row, _label, replacement)] = _queue_row_parts(overlay)
    assert replacement.text() == caption
    assert replacement.rect().contains(replacement.mapFrom(overlay, center))
    QtTest.QTest.mouseRelease(overlay.windowHandle(), QtCore.Qt.LeftButton, pos=center)
    assert requested == []
    QtTest.QTest.mouseClick(overlay.windowHandle(), QtCore.Qt.LeftButton, pos=center)
    assert requested == [token]


def test_a_waiting_insert_row_offers_dismiss_and_reads_as_not_inserted():
    """A transcript whose paste failed is not a transcription to cancel.

    Its row says Dismiss, carries its own kind for the stylesheet, and the
    button still reports the row's id through `queue_cancel_requested`, which
    the controller answers by dismissing the row.
    """
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    dismissed: list[int] = []
    overlay.queue_cancel_requested.connect(dismissed.append)

    overlay.set_transcription_queue(
        [
            (5, "#1 - local - small"),
            (-1, 'Not inserted - 12:00:00 - "hello"', QUEUE_ROW_KIND_UNDELIVERED),
        ]
    )

    (_row_a, label_a, button_a), (_row_b, label_b, button_b) = _queue_row_parts(overlay)
    assert button_a.text() == "Cancel"
    assert label_a.property("queueRowKind") == QUEUE_ROW_KIND_TRANSCRIPTION
    assert button_b.text() == "Dismiss"
    assert "history" in button_b.toolTip().lower()
    assert label_b.property("queueRowKind") == QUEUE_ROW_KIND_UNDELIVERED
    button_b.click()
    assert dismissed == [-1]


@pytest.mark.parametrize(
    ("items", "title"),
    [
        ([(1, "a"), (2, "b")], "Transcribing 2 recordings"),
        ([(-1, "x", QUEUE_ROW_KIND_UNDELIVERED)], "1 transcript not inserted"),
        (
            [
                (-1, "x", QUEUE_ROW_KIND_UNDELIVERED),
                (-2, "y", QUEUE_ROW_KIND_UNDELIVERED),
            ],
            "2 transcripts not inserted",
        ),
        (
            [(1, "a"), (-1, "x", QUEUE_ROW_KIND_UNDELIVERED)],
            "Transcribing 1 recording · 1 not inserted",
        ),
        (
            [(n, "a") for n in range(1, 13)]
            + [(-n, "x", QUEUE_ROW_KIND_UNDELIVERED) for n in range(1, 13)],
            "Transcribing 12 recordings · 12 not inserted",
        ),
    ],
)
def test_the_queue_title_counts_transcriptions_and_waiting_inserts_apart(items, title):
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()

    overlay.set_transcription_queue(items)

    assert overlay._queue_title_label.text() == title
    # The title is a plain label: a header wider than the controls row would
    # widen the overlay.
    assert (
        overlay._queue_header_widget.sizeHint().width()
        <= overlay._controls_widget.sizeHint().width()
    )


def _real_undelivered_labels():
    """The labels the controller sends for one waiting insert, as it sends them:
    not inserted, possibly inserted and from an earlier session."""
    text = "Please send the quarterly report to the whole team by Friday afternoon"
    created_at = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)
    entry = _UndeliveredInsert(
        row_id=-1, text=text, may_have_pasted=False, created_at=created_at
    )
    not_inserted = DictationController._undelivered_row_label(entry)
    entry.may_have_pasted = True
    possibly_inserted = DictationController._undelivered_row_label(entry)
    earlier_session = DictationController._undelivered_row_label(
        _UndeliveredInsert(
            row_id=-2,
            text=text,
            may_have_pasted=False,
            created_at=created_at,
            from_earlier_session=True,
        )
    )
    return not_inserted, possibly_inserted, earlier_session


def test_a_waiting_insert_row_moves_nothing_against_a_transcription_row():
    """No layout shift: every row button is one width whatever its caption,
    a row is as tall as a transcription row, and the overlay keeps its size
    and its header when waiting inserts join the queue -- with the labels the
    controller really sends, which are long enough to wrap. A failed re-paste
    turns "Not inserted" into "Possibly inserted, check the window" in place;
    as a wrapped label that grew the rows from 32 to 40 px and the overlay
    from 230 to 246 px (measured by the 2026-10-01 review)."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Processing", "Transcribing audio...", compact=False)
    header = [
        widget.geometry()
        for widget in (
            overlay._record_button,
            overlay._always_on_top_button,
            overlay._state_label,
            overlay._clear_button,
            overlay._copy_button,
        )
    ]
    job_one = "#1/2 Oldest · 12:00:00 · local · parakeet-tdt-0.6b-v3"
    job_two = "#2/2 Newest · 12:00:05 · local · parakeet-tdt-0.6b-v3"
    overlay.set_transcription_queue([(1, job_one), (2, job_two)])
    QtWidgets.QApplication.processEvents()
    plain_size = overlay.size()
    plain_rows = _queue_row_parts(overlay)
    plain_heights = [row.height() for row, _label, _button in plain_rows]
    plain_button = plain_rows[0][2].size()
    not_inserted, possibly_inserted, earlier_session = _real_undelivered_labels()
    assert len(possibly_inserted) > len(not_inserted), "precondition"
    assert earlier_session.startswith("From earlier session"), earlier_session

    for waiting in (not_inserted, possibly_inserted, earlier_session):
        overlay.set_transcription_queue(
            [
                (2, "#1 · 12:00:05 · local · parakeet-tdt-0.6b-v3"),
                (-1, waiting, QUEUE_ROW_KIND_UNDELIVERED),
            ]
        )
        QtWidgets.QApplication.processEvents()

        rows = _queue_row_parts(overlay)
        assert [button.size() for _row, _label, button in rows] == [plain_button] * 2
        for caption in ("Cancel", "Dismiss"):
            probe = QtWidgets.QPushButton(caption, rows[0][0])
            probe.setStyleSheet(rows[0][2].styleSheet())
            assert plain_button.width() >= probe.sizeHint().width(), caption
            probe.deleteLater()
        assert [row.height() for row, _label, _button in rows] == plain_heights, waiting
        # One line, the whole text in the tooltip and in `text()`.
        assert rows[1][1].text() == waiting
        assert rows[1][1].toolTip() == waiting
        assert overlay.size() == plain_size, waiting
        assert [
            widget.geometry()
            for widget in (
                overlay._record_button,
                overlay._always_on_top_button,
                overlay._state_label,
                overlay._clear_button,
                overlay._copy_button,
            )
        ] == header
    overlay.close()


def test_a_waiting_insert_row_is_coloured_apart_from_a_transcription_row():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Processing", "Transcribing audio...", compact=False)
    overlay.set_transcription_queue(
        [(1, "job one"), (-1, "job two", QUEUE_ROW_KIND_UNDELIVERED)]
    )
    QtWidgets.QApplication.processEvents()

    (_ra, label_a, _ba), (_rb, label_b, _bb) = _queue_row_parts(overlay)
    role = QtGui.QPalette.ColorRole.WindowText
    assert label_b.palette().color(role) != label_a.palette().color(role)
    assert label_b.font() == label_a.font()
    overlay.close()


@pytest.mark.parametrize("point_scale", [1.25, 1.5, 2.0])
def test_both_row_captions_fit_one_button_width_at_a_larger_system_font(point_scale):
    """At 9 pt the pinned 58 px already holds both captions; at Windows'
    larger text sizes each row button is grown, and it must grow for both
    captions, or a Dismiss row and a Cancel row wrap their labels at
    different widths and one of the captions clips."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original_font = app.font()
    try:
        scaled = QtGui.QFont(original_font)
        scaled.setPointSizeF(original_font.pointSizeF() * point_scale)
        app.setFont(scaled)
        overlay = OverlayUI()
        try:
            overlay.set_transcription_queue(
                [(1, "job one"), (-1, "job two", QUEUE_ROW_KIND_UNDELIVERED)]
            )
            (_ra, _la, cancel), (_rb, _lb, dismiss) = _queue_row_parts(overlay)
            assert cancel.size() == dismiss.size()
            for button, other in ((cancel, "Dismiss"), (dismiss, "Cancel")):
                original = button.text()
                button.setText(other)
                needed = button.sizeHint().width()
                button.setText(original)
                assert needed <= button.width(), (
                    f"{other} needs {needed} px, the button is {button.width()}"
                )
        finally:
            overlay.deleteLater()
    finally:
        app.setFont(original_font)


def test_the_status_of_every_row_stays_visible_with_real_model_names():
    """The rows are one elided line, so whatever tells a row's state must sit
    before the long part. "· Pending insert" at the end was cut off with real
    model names at the overlay's 470 px (the 2026-10-01 review)."""
    from types import SimpleNamespace

    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Processing", "Transcribing audio...", compact=False)
    jobs = [
        SimpleNamespace(
            engine="local",
            model=model,
            created_at=datetime(2026, 10, 1, 12, 0, second, tzinfo=UTC),
            insertion_deferred=True,
            settings=SimpleNamespace(language_mode="de"),
        )
        for second, model in (
            (0, "nemotron-3.5-asr-streaming-0.6b-int4"),
            (5, "granite-5.0-470m-turboctc-multi"),
        )
    ]
    labels = [
        DictationController._queue_job_label(job, rank=rank, total=len(jobs))
        for rank, job in enumerate(jobs, start=1)
    ]
    _not_inserted, possibly_inserted, earlier_session = _real_undelivered_labels()
    overlay.set_transcription_queue(
        [
            (1, labels[0]),
            (2, labels[1]),
            (-1, possibly_inserted, QUEUE_ROW_KIND_UNDELIVERED),
            (-2, earlier_session, QUEUE_ROW_KIND_UNDELIVERED),
        ]
    )
    QtWidgets.QApplication.processEvents()

    painted = [
        QtWidgets.QLabel.text(label)
        for _row, label, _button in _queue_row_parts(overlay)
    ]
    assert "Pending insert" in painted[0], painted
    assert "Pending insert" in painted[1], painted
    assert painted[2].startswith("Possibly inserted"), painted
    assert painted[3].startswith("From earlier session"), painted
    overlay.close()


_BADGE_TEXT = "12 not inserted · Ctrl+Alt+Shift+F10"


def _badge_fill(overlay) -> QtGui.QColor:
    """The badge's painted background, read inside its padding."""
    badge = overlay._not_inserted_badge
    image = badge.grab().toImage()
    return image.pixelColor(3, image.height() // 2)


@pytest.mark.parametrize("point_scale", [1.0, 1.25, 1.5])
def test_the_not_inserted_badge_holds_through_every_state_without_moving(point_scale):
    """Owner's request 2026-10-09: transcripts that were not inserted must be
    unmistakable while the next recording starts and runs. The badge sits in
    the queue panel's header, which no state change touches, so Listening
    cannot paint over it; it shows the whole count and hotkey at 9, 11.25
    and 13.5 pt; and showing it moves nothing -- not the overlay's size, not
    the header row's height, not the Clear queue button."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original_font = app.font()
    try:
        scaled = QtGui.QFont(original_font)
        scaled.setPointSizeF(original_font.pointSizeF() * point_scale)
        app.setFont(scaled)
        overlay = OverlayUI()
        try:
            _shown_offscreen(overlay)
            overlay.set_state("Error", "The transcript could not be inserted.")
            rows = [
                (-1, 'Not inserted · 12:00:00 · "one"', QUEUE_ROW_KIND_UNDELIVERED),
                (-2, 'Not inserted · 12:00:05 · "two"', QUEUE_ROW_KIND_UNDELIVERED),
            ]
            overlay.set_transcription_queue(rows)
            QtWidgets.QApplication.processEvents()
            size = overlay.size()
            header_height = overlay._queue_header_widget.height()
            clear = overlay._queue_clear_button.geometry()

            overlay.set_not_inserted_badge(_BADGE_TEXT, "Press it to insert them.")
            QtWidgets.QApplication.processEvents()

            badge = overlay._not_inserted_badge
            assert badge.isVisible()
            assert badge.text() == _BADGE_TEXT
            assert badge.toolTip() == "Press it to insert them."
            assert overlay.size() == size
            assert overlay._queue_header_widget.height() == header_height
            assert overlay._queue_clear_button.geometry() == clear
            assert badge.width() >= badge.sizeHint().width(), "the badge is cut off"
            assert badge.height() <= header_height
            shown = badge.geometry()
            for state in ("Listening", "Processing", "Done", "Error", "Idle"):
                overlay.set_state(state, "Recording...")
                QtWidgets.QApplication.processEvents()
                assert badge.isVisible(), state
                assert badge.geometry() == shown, state
                assert overlay.width() == size.width(), state
        finally:
            overlay.deleteLater()
    finally:
        app.setFont(original_font)


def test_the_not_inserted_badge_is_amber_not_error_red_or_listening_green():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_transcription_queue(
        [(-1, 'Not inserted · 12:00:00 · "one"', QUEUE_ROW_KIND_UNDELIVERED)]
    )
    overlay.set_not_inserted_badge("1 not inserted · Ctrl+Alt+F10")
    for state in ("Listening", "Error"):
        overlay.set_state(state, "x")
        QtWidgets.QApplication.processEvents()
        fill = _badge_fill(overlay)
        assert fill.red() > 200 and 120 < fill.green() < 220 and fill.blue() < 80, (
            state,
            fill.name(),
        )
        assert fill.name() != OVERLAY_STATE_COLORS[state].lower(), state
    overlay.close()


def test_the_queue_title_leaves_the_count_to_the_badge():
    """With the badge on, the title does not count the same rows a second
    time; without it (only "possibly inserted" rows) it still does."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    overlay.set_transcription_queue([(1, "a"), (-1, "x", QUEUE_ROW_KIND_UNDELIVERED)])
    assert (
        overlay._queue_title_label.text() == "Transcribing 1 recording · 1 not inserted"
    )

    overlay.set_not_inserted_badge("1 not inserted · Ctrl+Alt+F10")
    assert overlay._queue_title_label.text() == "Transcribing 1 recording"

    overlay.set_not_inserted_badge("")
    assert overlay._not_inserted_badge.isHidden()
    assert (
        overlay._queue_title_label.text() == "Transcribing 1 recording · 1 not inserted"
    )
    overlay.deleteLater()


def test_a_starting_dictation_is_not_painted_in_the_listening_green():
    """Until the microphone is open nothing is recorded, so the wait before
    "Speak now" must not look like Listening (owner, 2026-10-09: the overlay
    was green and the first seconds were missing). The state stays Listening
    for every control; only the label and the colour say "Starting"."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Listening", "Starting dictation.", compact=True, starting=True)
    QtWidgets.QApplication.processEvents()
    width = overlay.width()
    assert overlay._state_label.text() == "Starting"
    assert overlay._state_background == OVERLAY_STATE_COLORS["Starting"]
    assert OVERLAY_STATE_COLORS["Starting"] != OVERLAY_STATE_COLORS["Listening"]
    assert overlay.state == "Listening"
    overlay.set_state("Listening", "Speak now.", compact=True)
    QtWidgets.QApplication.processEvents()
    assert overlay._state_label.text() == "Listening"
    assert overlay._state_background == OVERLAY_STATE_COLORS["Listening"]
    assert overlay.width() == width
    overlay.close()


# -- Result colours ----------------------------------------------------------


def _luminance(color: QtGui.QColor) -> float:
    """WCAG relative luminance of an sRGB colour."""

    def linear(channel: int) -> float:
        value = channel / 255.0
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * linear(color.red())
        + 0.7152 * linear(color.green())
        + 0.0722 * linear(color.blue())
    )


def _contrast(first: QtGui.QColor, second: QtGui.QColor) -> float:
    """WCAG contrast ratio between two colours, 1:1 to 21:1."""
    bright, dark = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (bright + 0.05) / (dark + 0.05)


def _control_state(overlay) -> dict[str, tuple[bool, bool]]:
    """(enabled, hidden) of every control a result state decides."""
    controls = {
        "copy": overlay._copy_button,
        "edit": overlay._edit_button,
        "clear": overlay._clear_button,
        "retry": overlay._retry_button,
        "cancel": overlay._cancel_button,
        "insert": overlay._insert_button,
    }
    return {
        name: (button.isEnabled(), button.isHidden())
        for name, button in controls.items()
    }


def _painted_container_background(overlay) -> QtGui.QColor:
    """The container's fill as painted, read in the margin beside the header."""
    image = overlay._container.grab().toImage()
    return image.pixelColor(7, image.height() // 2)


def test_done_paints_a_dark_teal_with_high_contrast_text():
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Done", "This is the finished transcript.")
    QtWidgets.QApplication.processEvents()

    painted = _painted_container_background(overlay)
    assert 165 <= painted.hsvHue() <= 185, painted.name()
    role = QtGui.QPalette.ColorRole.WindowText
    for label in (overlay._state_label, overlay._detail_label):
        foreground = label.palette().color(role)
        assert _luminance(foreground) > _luminance(painted)
        assert _contrast(foreground, painted) >= 7.0
    assert overlay._state_label.text() == "Done"
    assert overlay._edit_button.isEnabled()
    overlay.close()


def test_a_not_inserted_transcript_is_a_warning_and_a_failure_without_one_stays_red():
    """Owner's decision 2026-10-17: a transcript that exists but was not (or
    maybe not) inserted is not an error -- the text is safe and Insert, Copy
    and Edit work -- so it is burnt orange under a word that says what
    happened. Red and "Error" stay for failures that left no transcript.
    The state is still Error for every control and check, like "Starting"
    is still Listening; only the label and the colour differ."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    text = "Insertion failed.\n\nthe transcript"

    overlay.set_state("Error", "Transcription failed.")
    assert overlay._state_label.text() == "Error"
    assert overlay._state_background == OVERLAY_STATE_COLORS["Error"]

    for warning, action in (
        (OVERLAY_WARNING_NOT_INSERTED, OVERLAY_ERROR_ACTION_INSERT),
        (OVERLAY_WARNING_CHECK_WINDOW, OVERLAY_ERROR_ACTION_NONE),
    ):
        overlay.set_state(
            "Error",
            text,
            copy_text="the transcript",
            error_action=action,
            editable=True,
            warning=warning,
        )
        QtWidgets.QApplication.processEvents()
        assert overlay._state_label.text() == warning
        assert overlay._state_background == OVERLAY_STATE_COLORS["Warning"]
        assert OVERLAY_STATE_COLORS["Warning"] != OVERLAY_STATE_COLORS["Error"]
        assert overlay.state == "Error"

        # Every control behaves exactly as in the red Error state it replaces.
        warned = _control_state(overlay)
        overlay.set_state(
            "Error",
            text,
            copy_text="the transcript",
            error_action=action,
            editable=True,
        )
        QtWidgets.QApplication.processEvents()
        assert overlay._state_label.text() == "Error"
        assert overlay._state_background == OVERLAY_STATE_COLORS["Error"]
        # The red Error that carries the offer (a real failure arrived over
        # a pending Insert offer) has the very same controls.
        assert _control_state(overlay) == warned
        if action == OVERLAY_ERROR_ACTION_INSERT:
            assert warned["insert"] == (True, False), "Insert is offered"
            assert warned["retry"][1] and warned["cancel"][1]

    # The next plain Error is red again, not left orange.
    overlay.set_state("Error", "Transcription failed.")
    assert overlay._state_label.text() == "Error"
    assert overlay._state_background == OVERLAY_STATE_COLORS["Error"]
    overlay.close()


def test_a_recording_without_signal_is_a_warning_that_keeps_recording():
    """A microphone that sends nothing during a recording (2026-11-24): the
    overlay says "No signal" in the warning colour, and the recording's
    controls stay those of Listening (Stop, Cancel), so the user can stop it."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_state("Listening", "Speak now.", compact=True)
    QtWidgets.QApplication.processEvents()
    listening = _control_state(overlay)

    overlay.set_state(
        "Listening",
        "The microphone delivered no signal.",
        compact=True,
        warning=OVERLAY_WARNING_NO_SIGNAL,
    )
    QtWidgets.QApplication.processEvents()

    assert overlay._state_label.text() == OVERLAY_WARNING_NO_SIGNAL
    assert overlay._state_background == OVERLAY_STATE_COLORS["Warning"]
    assert overlay.state == "Listening"
    assert _control_state(overlay) == listening
    assert overlay._record_button.text() == overlay_ui_module.RECORD_BUTTON_STOP_TEXT

    overlay.set_state("Listening", "Speak now.", compact=True)
    assert overlay._state_label.text() == "Listening"
    assert overlay._state_background == OVERLAY_STATE_COLORS["Listening"]
    overlay.close()


def test_the_warning_keeps_its_text_readable_and_the_badge_apart_from_it():
    """White text and the amber row labels stay readable (WCAG AA, 4.5:1) on
    the burnt-orange fill, and the not-inserted badge keeps a luminance
    contrast of at least 3:1 (WCAG's bar for a graphical object) against the
    fill it sits on: both are orange, so only their lightness tells them
    apart. Measured from what is painted, not from the constants."""
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    overlay = OverlayUI()
    _shown_offscreen(overlay)
    overlay.set_transcription_queue(
        [(-1, 'Not inserted · 12:00:00 · "one"', QUEUE_ROW_KIND_UNDELIVERED)]
    )
    overlay.set_not_inserted_badge("1 not inserted · Ctrl+Alt+F10")
    overlay.set_state(
        "Error",
        "Insertion failed.",
        error_action=OVERLAY_ERROR_ACTION_INSERT,
        warning=OVERLAY_WARNING_NOT_INSERTED,
    )
    QtWidgets.QApplication.processEvents()

    painted = _painted_container_background(overlay)
    assert painted.name() == OVERLAY_STATE_COLORS["Warning"], "the fill was not painted"
    role = QtGui.QPalette.ColorRole.WindowText
    white = overlay._state_label.palette().color(role)
    row_label = _queue_row_parts(overlay)[0][1]
    assert _contrast(white, painted) >= 4.5, _contrast(white, painted)
    assert _contrast(row_label.palette().color(role), painted) >= 4.5
    assert _contrast(_badge_fill(overlay), painted) >= 3.0, _contrast(
        _badge_fill(overlay), painted
    )
    # The red it replaces had the same property, so nothing was traded away.
    overlay.set_state("Error", "Transcription failed.")
    QtWidgets.QApplication.processEvents()
    assert _contrast(white, _painted_container_background(overlay)) >= 4.5
    overlay.close()


_STATE_WORD_CASES = [
    ("Idle", {}),
    ("Listening", {}),
    ("Processing", {}),
    ("Done", {}),
    ("Error", {}),
    # A real failure over a pending offer: red, with the offer's Insert.
    ("Error", {"error_action": OVERLAY_ERROR_ACTION_INSERT, "warning": None}),
    (
        "Error",
        {
            "error_action": OVERLAY_ERROR_ACTION_INSERT,
            "warning": OVERLAY_WARNING_NOT_INSERTED,
        },
    ),
    (
        "Error",
        {
            "error_action": OVERLAY_ERROR_ACTION_NONE,
            "warning": OVERLAY_WARNING_CHECK_WINDOW,
        },
    ),
    ("Listening", {"warning": OVERLAY_WARNING_NO_SIGNAL}),
]


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_scale", [1.0, 1.25, 1.5])
def test_the_warning_words_move_nothing_in_the_header_at_9_11_and_13_5_pt(point_scale):
    """The state label reserves the widest state word's width, so adding two
    wider words must not widen the overlay or shift the header. Checked at
    the three sizes Windows' Text size gives: every state, warnings
    included, leaves the label one rectangle, the overlay one width, and
    paints its word wholly inside that rectangle, centred on the overlay."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    original_font = app.font()
    try:
        scaled = QtGui.QFont(original_font)
        scaled.setPointSizeF(original_font.pointSizeF() * point_scale)
        app.setFont(scaled)
        overlay = OverlayUI()
        try:
            _shown_offscreen(overlay)
            bold = QtGui.QFont()
            bold.setBold(True)
            metrics = QtGui.QFontMetrics(bold)
            words = {"Idle", "Starting", "Listening", "Processing", "Done", "Error"}
            words.update(OVERLAY_WARNING_LABELS)
            widest = max(metrics.horizontalAdvance(word) for word in words)
            assert overlay._state_label.minimumWidth() >= widest, (
                "the label reserves less than its widest word needs"
            )
            boxes = set()
            widths = set()
            for state, kwargs in _STATE_WORD_CASES:
                overlay.set_state(state, "Some detail.", **kwargs)
                QtWidgets.QApplication.processEvents()
                label = overlay._state_label
                boxes.add(_state_label_box(overlay))
                widths.add(overlay.width())
                assert (
                    overlay._header_widget.sizeHint().width()
                    <= overlay._controls_widget.sizeHint().width()
                ), f"{label.text()!r} makes the header wider than the controls row"
                left, right = _painted_text_span(label)
                assert left > 0 and right < label.width() - 1, (
                    f"{label.text()!r} is clipped: glyphs {left}..{right} of "
                    f"{label.width()} px"
                )
                assert (
                    abs(_painted_status_centre(overlay) - _overlay_centre(overlay))
                    <= 1.0
                ), label.text()
            assert len(boxes) == 1, f"the status label moved between states: {boxes}"
            assert len(widths) == 1, f"the overlay changed width: {widths}"
        finally:
            overlay.deleteLater()
    finally:
        app.setFont(original_font)


def test_import_retires_retry_without_disturbing_other_overlay_actions(monkeypatch):
    overlay, _clock = _overlay_with_a_controlled_clock(monkeypatch)
    overlay.set_state("Error", "Failed. Use Retry.", copy_text="partial")
    overlay.retire_retry_offer()
    assert not overlay._retry_button.isEnabled()
    assert "History" in overlay.detail and overlay.copy_text == "partial"
    overlay.set_state("Error", "Insert this", error_action=OVERLAY_ERROR_ACTION_INSERT)
    overlay.retire_retry_offer()
    assert overlay._insert_button.isEnabled() and overlay.detail == "Insert this"
    overlay.set_state("Listening", "Current microphone")
    overlay.retire_retry_offer()
    assert overlay.state == "Listening" and overlay.detail == "Current microphone"
