"""Side-by-side benchmark transcripts with the differing words marked.

The Transcripts tab of a benchmark's details lists one row per run; ticking
two or more rows and pressing its Compare button shows their transcripts in a
window of their own, next to each other, one column per run. Which words
differ is decided by :mod:`stt_app.transcript_diff`; this module only lays
the columns out and paints those ranges.

One colour means "differs from the baseline" in every column (each column is
already one model, so a colour per model would say nothing new). It never
stands alone: a changed word is also underlined, a word of the baseline that
another column changes or drops has a dotted underline on a lighter tone, and
baseline words missing in a column are shown as the text ``[\u2212N]`` at the
place they are missing. The markers are not part of the transcript, so a copy
leaves them out.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from itertools import chain

from PySide6 import QtCore, QtGui, QtWidgets

from .benchmark_ui_state import RememberedBenchmarkWindow
from .dialog_style import DIALOG_TEXT_COLOR, make_label_selectable
from .gui_thread import GuiThreadReporter
from .settings_dialog_helpers import (
    _THREAD_START_ERRORS,
    ElidingLabel,
    configure_button_row,
)
from .transcript_diff import (
    MissingWords,
    TranscriptComparison,
    compare_to_baseline,
    merge_spans,
)

# The amber the benchmark tables already use for "Differs from run 1"
# (`#fff4cc`) is the lighter tone; the stronger one is the same hue, darker.
# Both carry the dialogs' text colour, at a contrast of 11.8:1 on the strong
# and 13.4:1 on the light tone (WCAG; at least 4.5:1 is checked by
# `tests/test_benchmark_transcript_compare.py`).
DIFFERENCE_BACKGROUND = "#fde68a"
BASELINE_DIFFERENCE_BACKGROUND = "#fff4cc"
DIFFERENCE_UNDERLINE = "#92400e"
COLUMN_MINIMUM_CHARACTERS = 30
_COLUMN_SPACING_PX = 8
_MINIMUM_TEXT_LINES = 6
_PENDING_DELAY_MS = 100
_PENDING_STATUS = "Comparing..."
_ComparisonKey = tuple[str, str, bool]
logger = logging.getLogger(__name__)
# Comparisons a window keeps, the least recently used dropped first: every
# baseline of six columns in one mode is 30 pairs. A pair keeps about one
# span per differing word, so the bound keeps a long session's memory flat.
COMPARISON_CACHE_LIMIT = 64
# It sits in the action row under the History table too, so it names what is
# compared and where the ticks are.
COMPARE_HINT = "To compare transcripts, tick two or more rows on the Transcripts tab."
COMPARE_NEEDS_TWO_HINT = "Comparing needs two or more runs with a transcript."
COMPARE_READY_HINT = "Shows the ticked transcripts side by side in a window."
COMPARE_WINDOW_HINT = (
    "Tick two or more rows in the Transcripts list to compare their transcripts here."
)
COMPARE_WINDOW_DEFAULT_SIZE = QtCore.QSize(1520, 860)
# The default size never exceeds this share of the screen's available area.
COMPARE_WINDOW_SCREEN_SHARE = 0.85
LEGEND_TEXT = (
    "Solid underline: changed or added. Dotted in baseline: changed or missing elsewhere. "
    "[\u2212N]: N baseline words missing here."
)
LEGEND_OFF_TEXT = (
    "Highlighting is off; each column still counts the words that differ "
    "from the baseline."
)


def missing_marker_text(count: int) -> str:
    """What stands where ``count`` baseline words are missing."""
    return f"[\u2212{count}]"


def compare_button_text(count: int) -> str:
    """The Transcripts tab's Compare button with ``count`` ticked rows."""
    return f"Compare ({count})..."


def difference_count_text(count: int) -> str:
    if count == 0:
        return "No words differ from the baseline"
    if count == 1:
        return "1 word differs from the baseline"
    return f"{count} words differ from the baseline"


@dataclass(frozen=True)
class ComparedTranscript:
    """One ticked run: its identity, its column heading and its text."""

    key: str
    title: str
    figures: str
    text: str


def _utf16_text(units: bytes, begin: int, end: int | None = None) -> str:
    """Code units ``begin`` to ``end`` of UTF-16LE ``units`` as text."""
    stop = None if end is None else 2 * end
    return units[2 * begin : stop].decode("utf-16-le", "surrogatepass")


def _format(background: str, underline: QtGui.QTextCharFormat.UnderlineStyle):
    text_format = QtGui.QTextCharFormat()
    text_format.setBackground(QtGui.QColor(background))
    text_format.setForeground(QtGui.QColor(DIALOG_TEXT_COLOR))
    text_format.setUnderlineStyle(underline)
    text_format.setUnderlineColor(QtGui.QColor(DIFFERENCE_UNDERLINE))
    return text_format


def _compare_pair(key: _ComparisonKey, reporter: GuiThreadReporter) -> None:
    baseline, other, exact = key
    try:
        result = compare_to_baseline(baseline, other, exact=exact)
    except Exception:
        logger.exception("Could not compare benchmark transcripts")
        result = None
    reporter.post("_comparison_finished", key, result)


class TranscriptTextView(QtWidgets.QPlainTextEdit):
    """A read-only transcript that can show marks; a copy omits the markers.

    The ``[\u2212N]`` markers are inserted into the document so they take their
    place in the line, which makes them part of the text Qt would copy.
    Their document ranges are kept, and the copy removes them again.
    """

    keyboard_scrolled = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setTextInteractionFlags(
            QtCore.Qt.TextSelectableByMouse | QtCore.Qt.TextSelectableByKeyboard
        )
        self._marker_ranges: list[tuple[int, int]] = []

    def sizeHint(self) -> QtCore.QSize:
        # A scroll area prefers 192 px, and a layout of word-wrapped labels
        # sizes by preference (height for width), so a column's text took
        # 192 px even in a 54 px area. Given a minimum, prefer that.
        hint = super().sizeHint()
        if self.minimumHeight() > 0:
            hint.setHeight(self.minimumHeight())
        return hint

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        # Editor keys can move the scrollbar without a slider action.
        bar = self.verticalScrollBar()
        previous = bar.value()
        super().keyPressEvent(event)
        if bar.value() != previous:
            self.keyboard_scrolled.emit()

    def setPlainText(self, text: str) -> None:
        self._marker_ranges = []
        # Qt inserts plain text using the current cursor's character format.
        # The previous render may have put that cursor on a marked first word.
        super().setPlainText("")
        self.setCurrentCharFormat(QtGui.QTextCharFormat())
        if text:
            super().setPlainText(text)

    def show_marked(
        self,
        text: str,
        spans: tuple[tuple[int, int], ...],
        span_format: QtGui.QTextCharFormat,
        missing: tuple[MissingWords, ...] = (),
    ) -> None:
        """Show ``text`` with ``spans`` in ``span_format`` and the markers."""
        cursor = self.textCursor()
        selection = (
            (
                self._transcript_position(cursor.anchor()),
                self._transcript_position(cursor.position()),
            )
            if cursor.hasSelection()
            else None
        )
        if spans or missing:
            self._insert_marked_text(text, spans, span_format, missing)
        else:
            self.setPlainText(text)
        if selection is not None:
            anchor, position = selection
            cursor = self.textCursor()
            cursor.setPosition(self._document_position(anchor))
            cursor.setPosition(
                self._document_position(position), QtGui.QTextCursor.KeepAnchor
            )
            self.setTextCursor(cursor)

    def _transcript_position(self, position: int) -> int:
        """Translate a document position to a UTF-16 offset without markers."""
        inserted = 0
        for start, end in self._marker_ranges:
            if position <= start:
                break
            inserted += min(position, end) - start
        return position - inserted

    def _document_position(self, position: int) -> int:
        """Translate a UTF-16 transcript offset after markers have changed."""
        for start, end in self._marker_ranges:
            if position <= start:
                break
            position += end - start
        return position

    def _insert_marked_text(
        self,
        text: str,
        spans: tuple[tuple[int, int], ...],
        span_format: QtGui.QTextCharFormat,
        missing: tuple[MissingWords, ...],
    ) -> None:
        self.setPlainText("")
        marker_format = _format(
            DIFFERENCE_BACKGROUND, QtGui.QTextCharFormat.SingleUnderline
        )
        # A span starts at a word; a marker before the word at that position
        # sorts first (0 before 1), a marker after a span's end follows it.
        events = sorted(
            chain(
                ((start, 1, end, 0) for start, end in spans),
                ((item.position, 0, item.position, item.count) for item in missing),
            )
        )
        cursor = QtGui.QTextCursor(self.document())
        cursor.beginEditBlock()
        plain = QtGui.QTextCharFormat()
        done = 0
        for start, kind, end, count in events:
            if start > done:
                cursor.insertText(text[done:start], plain)
                done = start
            if kind == 1:
                cursor.insertText(text[start:end], span_format)
                done = end
                continue
            marker = missing_marker_text(count)
            if done > 0 and not text[done - 1].isspace():
                marker = " " + marker
            if done < len(text) and not text[done].isspace():
                marker += " "
            begin = cursor.position()
            cursor.insertText(marker, marker_format)
            self._marker_ranges.append((begin, cursor.position()))
        if done < len(text):
            cursor.insertText(text[done:], plain)
        cursor.endEditBlock()
        self.moveCursor(QtGui.QTextCursor.Start)

    def transcript_text(self, start: int, end: int) -> str:
        """The document between ``start`` and ``end`` without the markers.

        Positions count UTF-16 code units, the unit of a Qt document: a
        character outside the Basic Multilingual Plane (an emoji, a rare CJK
        character) takes two of them and is one character of a Python string,
        so the selection is cut as UTF-16 (sliced as `str`, a copy lost one
        character after the marker for every such character before it).
        """
        cursor = QtGui.QTextCursor(self.document())
        cursor.setPosition(start)
        cursor.setPosition(end, QtGui.QTextCursor.KeepAnchor)
        # One code unit per document position, paragraph breaks as U+2029.
        units = cursor.selectedText().encode("utf-16-le", "surrogatepass")
        kept: list[str] = []
        position = start
        for marker_start, marker_end in self._marker_ranges:
            if marker_end <= start or marker_start >= end:
                continue
            kept.append(
                _utf16_text(
                    units, position - start, max(position, marker_start) - start
                )
            )
            position = max(position, marker_end)
        kept.append(_utf16_text(units, position - start))
        return "".join(kept).replace("\u2029", "\n")

    def createMimeDataFromSelection(self) -> QtCore.QMimeData:
        cursor = self.textCursor()
        data = QtCore.QMimeData()
        data.setText(
            self.transcript_text(cursor.selectionStart(), cursor.selectionEnd())
        )
        return data


class TranscriptComparePane(QtWidgets.QWidget):
    """The ticked runs' transcripts side by side, with the comparison controls.

    One column per ticked run, in the order they were ticked. With fewer than
    two it says what to do instead.
    """

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._transcripts: list[ComparedTranscript] = []
        self._baseline_key = ""
        self._columns: list[_CompareColumn] = []
        self._comparisons: OrderedDict[_ComparisonKey, TranscriptComparison] = (
            OrderedDict()
        )
        self._pairs: dict[str, _ComparisonKey] = {}
        # Keep every displayed result even if the bounded cache evicts it.
        self._results: dict[_ComparisonKey, TranscriptComparison | None] = {}
        self._worker_running = False
        self._paused = False
        self._show_pending = False
        self._pending_timer = QtCore.QTimer(self)
        self._pending_timer.setSingleShot(True)
        self._pending_timer.setTimerType(QtCore.Qt.PreciseTimer)
        self._pending_timer.setInterval(_PENDING_DELAY_MS)
        self._pending_timer.timeout.connect(self._show_pending_status)
        self._syncing_scroll = False
        self._scroll_share = 0.0
        self._scroll_restore = QtCore.QTimer(self)
        self._scroll_restore.setSingleShot(True)
        self._scroll_restore.timeout.connect(self._restore_scroll)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.hint_label = QtWidgets.QLabel(COMPARE_WINDOW_HINT)
        self.hint_label.setWordWrap(True)
        self.hint_label.setAlignment(QtCore.Qt.AlignCenter)
        layout.addWidget(self.hint_label, 1)

        self.controls = QtWidgets.QWidget()
        controls_layout = QtWidgets.QVBoxLayout(self.controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(4)
        # Baseline and the two switches share a row when it is wide enough
        # and stack in two rows when it is not (`resizeEvent`).
        self._option_row = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.LeftToRight)
        self._option_row.setSpacing(12)
        baseline_row = QtWidgets.QHBoxLayout()
        baseline_row.setSpacing(6)
        baseline_label = QtWidgets.QLabel("&Baseline:")
        self.baseline_combo = QtWidgets.QComboBox()
        self.baseline_combo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.baseline_combo.setMinimumContentsLength(16)
        self.baseline_combo.setToolTip(
            "The transcript every other column is compared with."
        )
        baseline_label.setBuddy(self.baseline_combo)
        baseline_row.addWidget(baseline_label)
        baseline_row.addWidget(self.baseline_combo, 1)
        switch_row = QtWidgets.QHBoxLayout()
        switch_row.setSpacing(12)
        self.highlight_checkbox = QtWidgets.QCheckBox("&Highlight differences")
        self.highlight_checkbox.setChecked(True)
        self.ignore_case_checkbox = QtWidgets.QCheckBox("&Ignore case and punctuation")
        self.ignore_case_checkbox.setChecked(True)
        self.ignore_case_checkbox.setToolTip(
            "Off compares the words exactly as written."
        )
        switch_row.addWidget(self.highlight_checkbox)
        switch_row.addWidget(self.ignore_case_checkbox)
        switch_row.addStretch(1)
        self._option_row.addLayout(baseline_row, 1)
        self._option_row.addLayout(switch_row)
        self._baseline_row = baseline_row
        self._switch_row = switch_row
        controls_layout.addLayout(self._option_row)
        self.legend_label = QtWidgets.QLabel(LEGEND_TEXT)
        self.legend_label.setWordWrap(True)
        make_label_selectable(self.legend_label)
        controls_layout.addWidget(self.legend_label)
        self.controls.hide()
        layout.addWidget(self.controls)

        self.columns_area = QtWidgets.QScrollArea()
        self.columns_area.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.columns_area.setWidgetResizable(True)
        # Each transcript scrolls itself; this bar appears only when the window
        # is too short for all rows, which wrap to the available width.
        self.columns_area.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.columns_area.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        content = QtWidgets.QWidget()
        self._column_rows = QtWidgets.QVBoxLayout(content)
        self._column_rows.setContentsMargins(0, 0, 0, 0)
        self._column_rows.setSpacing(_COLUMN_SPACING_PX)
        self.columns_area.setWidget(content)
        self._row_sizes: tuple[int, ...] = ()
        self._layout_timer = QtCore.QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._arrange_columns)
        self.columns_area.viewport().installEventFilter(self)
        self.columns_area.hide()
        layout.addWidget(self.columns_area, 1)

        self.baseline_combo.currentIndexChanged.connect(self._on_baseline_changed)
        self.highlight_checkbox.toggled.connect(self._render)
        self.ignore_case_checkbox.toggled.connect(self._update_comparisons)

    @property
    def comparing(self) -> bool:
        return len(self._transcripts) >= 2

    @property
    def baseline_key(self) -> str:
        return self._baseline_key

    @property
    def columns(self) -> list[_CompareColumn]:
        return list(self._columns)

    def set_transcripts(
        self, ticked: list[ComparedTranscript], markable_count: int
    ) -> None:
        """Show ``ticked`` side by side, in this order, when two or more.

        ``markable_count`` is how many rows could be ticked, which decides
        what the hint says while fewer than two are.
        """
        self.hint_label.setText(
            COMPARE_WINDOW_HINT if markable_count >= 2 else COMPARE_NEEDS_TWO_HINT
        )
        if ticked == self._transcripts:
            return
        self._transcripts = list(ticked)
        if not self.comparing:
            self._baseline_key = ""
            self._set_columns([])
            self._update_comparisons()
            self.controls.hide()
            self.columns_area.hide()
            self.hint_label.show()
            return
        keys = [transcript.key for transcript in ticked]
        if self._baseline_key not in keys:
            # The first ticked run, until the reader picks another.
            self._baseline_key = keys[0]
        blocked = self.baseline_combo.blockSignals(True)
        self.baseline_combo.clear()
        for transcript in ticked:
            self.baseline_combo.addItem(transcript.title, transcript.key)
            self.baseline_combo.setItemData(
                self.baseline_combo.count() - 1,
                transcript.title,
                QtCore.Qt.ToolTipRole,
            )
        self.baseline_combo.setCurrentIndex(keys.index(self._baseline_key))
        self.baseline_combo.blockSignals(blocked)
        self._set_columns(ticked)
        self.hint_label.hide()
        self.controls.show()
        self.columns_area.show()
        self._update_comparisons()

    def column_minimum_width(self) -> int:
        """The width a column needs to share a row with another column."""
        return self.fontMetrics().averageCharWidth() * COLUMN_MINIMUM_CHARACTERS

    def two_columns_width(self) -> int:
        """The width that shows two whole columns and the options in one row."""
        return max(
            2 * self.column_minimum_width()
            + _COLUMN_SPACING_PX
            + self.columns_area.verticalScrollBar().sizeHint().width(),
            self._options_width(),
        )

    def _options_width(self) -> int:
        """The width the baseline picker and both switches need in one row."""
        return (
            self._baseline_row.minimumSize().width()
            + self._option_row.spacing()
            + self._switch_row.sizeHint().width()
        )

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._arrange_option_row(event.size().width())

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if (
            watched is self.columns_area.viewport()
            and event.type() == QtCore.QEvent.Resize
        ):
            # The viewport also resizes when the vertical bar appears.
            self._layout_timer.start()
            self._scroll_restore.start()
        return super().eventFilter(watched, event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        super().hideEvent(event)
        if not event.spontaneous():
            self._paused = True
            self._pending_timer.stop()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        # A hidden scroll area still has its placeholder viewport size when
        # transcripts are set. Qt has assigned the real size by this event,
        # but a queued reflow can run after the window is already on screen.
        viewport = self.columns_area.viewport()
        for _ in range(2):
            width = viewport.width()
            self._layout_timer.stop()
            self._arrange_columns()
            self._column_rows.activate()
            # Re-evaluate the content size against the rows' minimum height.
            # If that adds or removes the scrollbar, reflow at the new width.
            self.columns_area.setWidgetResizable(True)
            if viewport.width() == width:
                break
        for index in range(self._column_rows.count()):
            self._column_rows.itemAt(index).widget().layout().activate()
        if self._paused:
            self._paused = False
            self._update_comparisons()

    def _arrange_option_row(self, width: int) -> None:
        direction = (
            QtWidgets.QBoxLayout.LeftToRight
            if width >= self._options_width()
            else QtWidgets.QBoxLayout.TopToBottom
        )
        if self._option_row.direction() != direction:
            self._option_row.setDirection(direction)

    def _on_baseline_changed(self, index: int) -> None:
        key = self.baseline_combo.itemData(index)
        if isinstance(key, str) and key:
            self._baseline_key = key
            self._update_comparisons()

    def _set_columns(self, ticked: list[ComparedTranscript]) -> None:
        for column in self._columns:
            bar = column.view.verticalScrollBar()
            column.view.keyboard_scrolled.disconnect()
            bar.valueChanged.disconnect()
            bar.actionTriggered.disconnect()
            bar.rangeChanged.disconnect(self._schedule_scroll_restore)
        self._columns = [_CompareColumn(transcript) for transcript in ticked]
        self._row_sizes = ()
        self._scroll_share = 0.0
        if not self._columns:
            self._delete_column_rows()
            return
        for column in self._columns:
            bar = column.view.verticalScrollBar()
            bar.valueChanged.connect(
                lambda _value, source=bar: self._sync_scroll(source)
            )
            bar.actionTriggered.connect(
                lambda _action, source=bar: self._sync_scroll(source, action=True)
            )
            column.view.keyboard_scrolled.connect(
                lambda source=bar: self._sync_scroll(source, action=True)
            )
            bar.rangeChanged.connect(self._schedule_scroll_restore)
        self._arrange_columns()

    def _delete_column_rows(self) -> None:
        while self._column_rows.count():
            row = self._column_rows.takeAt(0).widget()
            row.hide()
            row.deleteLater()

    def _arrange_columns(self) -> None:
        if not self._columns:
            return
        width = self.columns_area.viewport().width()
        capacity = max(
            1,
            (width + _COLUMN_SPACING_PX)
            // (self.column_minimum_width() + _COLUMN_SPACING_PX),
        )
        row_count = (len(self._columns) + capacity - 1) // capacity
        per_row, extra = divmod(len(self._columns), row_count)
        row_sizes = (per_row + 1,) * extra + (per_row,) * (row_count - extra)
        if row_sizes != self._row_sizes:
            self._scroll_restore.start()
            self._place_columns(row_sizes)

        columns = iter(self._columns)
        for count in row_sizes:
            column_width = (width - (count - 1) * _COLUMN_SPACING_PX) // count
            for _ in range(count):
                next(columns).arrange_summary(column_width)
        rows = [self._column_rows.itemAt(index).widget() for index in range(row_count)]
        minimum_height = max(
            max(
                row.layout().minimumHeightForWidth(width),
                row.layout().minimumSize().height(),
            )
            for row in rows
        )
        for row in rows:
            row.setMinimumHeight(minimum_height)

    def _place_columns(self, row_sizes: tuple[int, ...]) -> None:
        self._delete_column_rows()
        self._row_sizes = row_sizes
        columns = iter(self._columns)
        for count in row_sizes:
            row = QtWidgets.QWidget()
            grid = QtWidgets.QGridLayout(row)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(_COLUMN_SPACING_PX)
            grid.setVerticalSpacing(2)
            grid.setRowStretch(2, 1)
            self._column_rows.addWidget(row, 1)
            for index in range(count):
                column = next(columns)
                for line, widget in enumerate(
                    (column.title_label, column.summary, column.view)
                ):
                    grid.addWidget(widget, line, index)
                    widget.show()
                grid.setColumnStretch(index, 1)
            row.show()

    def _sync_scroll(
        self, source: QtWidgets.QScrollBar, *, action: bool = False
    ) -> None:
        """Keep every column at the same place, as a share of its length.

        A share, not a line number: the texts differ in length, and the same
        sentence sits at about the same share of each transcript.
        """
        if self._syncing_scroll or (self._scroll_restore.isActive() and not action):
            return
        if source.maximum() > 0:
            self._scroll_share = source.sliderPosition() / source.maximum()
            if action:
                # Qt emits actionTriggered before applying the new value.
                self._scroll_restore.start()
            else:
                self._restore_scroll()

    def _schedule_scroll_restore(self, _minimum: int, _maximum: int) -> None:
        # Qt can clamp a value or discover more wrapped lines when the range
        # changes. Keep the last reading position and apply it to the new range.
        self._scroll_restore.start()

    def _restore_scroll(self) -> None:
        self._syncing_scroll = True
        try:
            for column in self._columns:
                bar = column.view.verticalScrollBar()
                bar.setValue(round(self._scroll_share * bar.maximum()))
        finally:
            self._syncing_scroll = False

    def _update_comparisons(self) -> None:
        self._pairs = {}
        if self.comparing:
            baseline = next(
                row.text for row in self._transcripts if row.key == self._baseline_key
            )
            exact = not self.ignore_case_checkbox.isChecked()
            self._pairs = {
                row.key: (baseline, row.text, exact)
                for row in self._transcripts
                if row.key != self._baseline_key
            }
        previous = self._results
        self._results = {}
        for key in dict.fromkeys(self._pairs.values()):
            if key in self._comparisons:
                self._results[key] = self._comparisons[key]
                self._comparisons.move_to_end(key)
            elif key in previous:
                self._results[key] = previous[key]

        self._show_pending = False
        self._pending_timer.stop()
        if not self._paused:
            self._render()
            self._start_next_comparison()

    def _start_next_comparison(self) -> None:
        pending = [key for key in self._pairs.values() if key not in self._results]
        if not pending or self._paused:
            self._pending_timer.stop()
            return
        if not self._show_pending and not self._pending_timer.isActive():
            self._pending_timer.start()
        if self._worker_running:
            return

        # Do one pair at a time. If the selection changes during a slow pair,
        # its successors come from the current view instead of the old one.
        self._worker_running = True
        try:
            threading.Thread(
                target=_compare_pair,
                args=(pending[0], GuiThreadReporter(self)),
                name="benchmark_transcript_compare",
                daemon=True,
            ).start()
        except _THREAD_START_ERRORS:
            logger.exception("Could not start the benchmark comparison thread")
            self._worker_running = False
            self._results.update(dict.fromkeys(pending))
            self._pending_timer.stop()
            self._render()

    def _comparison_finished(
        self, key: _ComparisonKey, result: TranscriptComparison | None
    ) -> None:
        self._worker_running = False
        if result is not None:
            self._comparisons[key] = result
            if len(self._comparisons) > COMPARISON_CACHE_LIMIT:
                self._comparisons.popitem(last=False)
        if key in self._pairs.values():
            self._results[key] = result
            if not self._paused:
                self._render()
        self._start_next_comparison()

    def _show_pending_status(self) -> None:
        self._show_pending = True
        self._render()

    def _render(self) -> None:
        if not self.comparing or self._paused:
            return
        highlight = self.highlight_checkbox.isChecked()
        self.legend_label.setText(LEGEND_TEXT if highlight else LEGEND_OFF_TEXT)
        self._syncing_scroll = True
        try:
            self._paint_columns(highlight)
        finally:
            self._syncing_scroll = False
        self._layout_timer.start()
        self._restore_scroll()

    def _paint_columns(self, highlight: bool) -> None:
        changed_format = _format(
            DIFFERENCE_BACKGROUND, QtGui.QTextCharFormat.SingleUnderline
        )
        baseline_format = _format(
            BASELINE_DIFFERENCE_BACKGROUND, QtGui.QTextCharFormat.DotLine
        )
        for column in self._columns:
            if column.key == self._baseline_key:
                column.set_status("Baseline")
                spans = (
                    merge_spans(
                        chain.from_iterable(
                            result.baseline_spans
                            for result in self._results.values()
                            if result is not None
                        )
                    )
                    if highlight
                    else ()
                )
                column.show(spans, baseline_format)
                continue
            key = self._pairs[column.key]
            result = self._results.get(key)
            if result is None:
                if key in self._results:
                    column.set_status("Comparison failed")
                else:
                    column.set_status(_PENDING_STATUS if self._show_pending else "")
                column.show((), changed_format)
                continue
            column.set_status(difference_count_text(result.differing_words))
            column.show(
                result.changed_spans if highlight else (),
                changed_format,
                result.missing if highlight else (),
            )


class _CompareColumn:
    """The widgets of one column: heading lines and the transcript."""

    def __init__(self, transcript: ComparedTranscript) -> None:
        self.transcript = transcript
        self.title_label = QtWidgets.QLabel(transcript.title)
        self.title_label.setWordWrap(True)
        title_font = self.title_label.font()
        title_font.setBold(True)
        self.title_label.setFont(title_font)
        self.title_label.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
        self.title_label.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred
        )
        make_label_selectable(self.title_label)
        self.summary = QtWidgets.QWidget()
        self.summary.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred
        )
        self._summary_layout = QtWidgets.QBoxLayout(
            QtWidgets.QBoxLayout.LeftToRight, self.summary
        )
        self._summary_layout.setContentsMargins(0, 0, 0, 0)
        self.figures_label = ElidingLabel(transcript.figures)
        self.figures_label.setSizePolicy(
            QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed
        )
        # Size the one-line status while it has text, then start with it blank.
        self.status_label = ElidingLabel(_PENDING_STATUS)
        for label in (self.figures_label, self.status_label):
            make_label_selectable(label)
            label.setFixedHeight(label.sizeHint().height())
        self.status_label.setText("")
        self._summary_layout.addWidget(self.figures_label)
        self._summary_layout.addWidget(self.status_label, 1)
        self.status = ""
        self._shown: tuple[object, ...] | None = None
        self.view = TranscriptTextView()
        self.view.setAccessibleName(f"Transcript of {transcript.title}")
        # The outer area scrolls once there is no room for six lines per row.
        self.view.setMinimumHeight(
            _MINIMUM_TEXT_LINES * self.view.fontMetrics().lineSpacing()
            + 2 * self.view.frameWidth()
            + round(2 * self.view.document().documentMargin())
        )

    @property
    def key(self) -> str:
        return self.transcript.key

    def arrange_summary(self, width: int) -> None:
        metrics = self.figures_label.fontMetrics()
        figures_width = metrics.horizontalAdvance(self.transcript.figures)
        status_width = metrics.horizontalAdvance(difference_count_text(0))
        inline = width >= figures_width + _COLUMN_SPACING_PX + status_width
        self._summary_layout.setDirection(
            QtWidgets.QBoxLayout.LeftToRight
            if inline
            else QtWidgets.QBoxLayout.TopToBottom
        )
        self._summary_layout.setSpacing(_COLUMN_SPACING_PX if inline else 0)
        self.figures_label.setFixedWidth(min(width, figures_width))

    def set_status(self, status: str) -> None:
        if self.status == status:
            return
        self.status = status
        self.status_label.setText(status)

    def show(
        self,
        spans: tuple[tuple[int, int], ...],
        span_format: QtGui.QTextCharFormat,
        missing: tuple[MissingWords, ...] = (),
    ) -> None:
        shown = (spans, missing, span_format if spans else None)
        if self._shown == shown:
            return
        self._shown = shown
        self.view.show_marked(self.transcript.text, spans, span_format, missing)


class TranscriptCompareWindow(RememberedBenchmarkWindow):
    """The ticked transcripts side by side, in a window of their own.

    Under the Transcripts list there was room for about four lines of each
    text (docs/agents/benchmark.md), so the comparison has its own resizable
    window. One per details view: its owner keeps it, feeds it the ticked rows
    while it is open and closes it with the run or with its own window. It is
    the owner's child, so it is destroyed with it.
    """

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__("compare_window", parent)
        self.setModal(False)
        for flag in (
            QtCore.Qt.Window,
            QtCore.Qt.WindowSystemMenuHint,
            QtCore.Qt.WindowMinimizeButtonHint,
            QtCore.Qt.WindowMaximizeButtonHint,
            QtCore.Qt.WindowCloseButtonHint,
        ):
            self.setWindowFlag(flag, True)
        self.set_run_title("")

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)
        self.pane = TranscriptComparePane()
        layout.addWidget(self.pane, 1)
        actions = QtWidgets.QHBoxLayout()
        configure_button_row(actions)
        self.close_button = QtWidgets.QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        actions.addStretch(1)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)

        self.setMinimumSize(self._minimum_size())
        self.resize(self._default_size())
        self.restore_remembered_size()

    def set_run_title(self, title: str) -> None:
        """Name the run, as its results window does."""
        self.setWindowTitle(
            f"Compare transcripts · {title}" if title else "Compare transcripts"
        )

    def _minimum_size(self) -> QtCore.QSize:
        """Two whole columns and the options in one row; in height the
        controls, headings of up to five lines and six lines of text."""
        margins = self.layout().contentsMargins()
        width = self.pane.two_columns_width()
        line = self.fontMetrics().lineSpacing()
        controls = self.pane.controls.heightForWidth(width)
        if controls < 0:
            controls = self.pane.controls.sizeHint().height()
        height = (
            controls
            + self.pane.layout().spacing()
            + (5 + _MINIMUM_TEXT_LINES) * line
            + 2 * self.layout().spacing()
            + self.close_button.sizeHint().height()
        )
        return QtCore.QSize(
            width + margins.left() + margins.right(),
            height + margins.top() + margins.bottom(),
        )

    def _default_size(self) -> QtCore.QSize:
        size = QtCore.QSize(COMPARE_WINDOW_DEFAULT_SIZE)
        screen = self.screen() or QtGui.QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableSize()
            size = size.boundedTo(
                QtCore.QSize(
                    int(available.width() * COMPARE_WINDOW_SCREEN_SHARE),
                    int(available.height() * COMPARE_WINDOW_SCREEN_SHARE),
                )
            )
        return size.expandedTo(self.minimumSize())
