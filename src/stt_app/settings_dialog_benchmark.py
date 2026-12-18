"""Settings dialog: benchmark mixin (split from settings_dialog.py)."""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets

from .app_icon import load_app_icon
from .benchmark_environment import (
    BenchmarkEnvironment,
    collect_benchmark_environment,
    framework_groups,
)
from .benchmark_history import (
    BenchmarkHistoryEntry,
    BenchmarkOptions,
    export_benchmark_entry,
)
from .benchmark_transcript_compare import (
    COMPARE_HINT,
    COMPARE_NEEDS_TWO_HINT,
    COMPARE_READY_HINT,
    ComparedTranscript,
    TranscriptCompareWindow,
    compare_button_text,
)
from .benchmark_ui_state import BenchmarkUIStateStore, RememberedBenchmarkWindow
from .clipboard_copy import copy_text
from .config import (
    LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS,
    RETIRED_LOCAL_MODEL_SUCCESSORS,
    VALID_MODEL_SIZES,
)
from .dialog_style import make_label_selectable
from .local_benchmark import (
    BenchmarkCancelled,
    BenchmarkCase,
    BenchmarkRun,
    PlannedBenchmarkCase,
    _format_number,
    _format_seconds,
    benchmark_compute_type_label,
    benchmark_option_applies,
    benchmark_request_note,
    benchmark_run_cpu_clock,
    format_benchmark_summary,
    measured_fastest_devices,
    normalize_webgpu_benchmark_devices,
    planned_benchmark_cases,
    uncomparable_device_models,
)
from .persistence import publish_new_file
from .settings_dialog_helpers import (
    _INLINE_FIELD_BUTTON_SPACING_PX,
    _THREAD_START_ERRORS,
    BENCHMARK_GPU_CPU_COMPARISON_LABEL,
    BENCHMARK_STATUS_LABELS,
    ElidingLabel,
    _benchmark_status_text,
    _emit_background_signal,
    _WheelPassthroughComboBox,
    _WheelPassthroughSpinBox,
    compact_table_row_height,
    configure_button_row,
    exception_reason,
    local_model_short_label,
    onnx_device_label,
    unlabelled_row_label,
)
from .settings_store import auto_first_onnx_device
from .ui_feedback import reserve_button_width_for_texts, restore_vertical_scrollbar

logger = logging.getLogger(__name__)

_BENCHMARK_WINDOW_DEFAULT_SIZE = QtCore.QSize(860, 880)
_BENCHMARK_WINDOW_MINIMUM_SIZE = QtCore.QSize(680, 560)
_BENCHMARK_RESULTS_WINDOW_DEFAULT_SIZE = QtCore.QSize(1100, 870)
_BENCHMARK_RESULTS_WINDOW_MINIMUM_SIZE = QtCore.QSize(560, 400)
_BENCHMARK_COMPACT_BUTTON_WIDTH_PX = 110
_BENCHMARK_SURFACE_BORDER = "#b8c2d2"
_BENCHMARK_SURFACE_GRID = "#e3e8ef"
_BENCHMARK_SURFACE_HEADER_BG = "#f2f5f9"
_BENCHMARK_SURFACE_HEADER_FG = "#33415c"
_BENCHMARK_NO_TRANSCRIPT_TEXT = "No transcript text is available for this run."
# A transcript row's key figures, the heading of its comparison column.
_TRANSCRIPT_FIGURES_ROLE = QtCore.Qt.UserRole + 3
# The run identity of a benchmark still running (`_BenchmarkDetailsView`).
_LIVE_RUN = "\x00live"


def _benchmark_run_figures(run: BenchmarkRun) -> str:
    words = "1 word" if run.transcript_words == 1 else f"{run.transcript_words} words"
    return (
        f"RTF {_format_number(run.real_time_factor)} · "
        f"{_format_seconds(run.seconds)} · {words}"
    )


# Every rule is scoped to a widget type on purpose. An unscoped property block
# is inherited by *all* children, so a bare `border: 1px; border-radius: 4px`
# gave every single header section and the corner button its own rounded box.
_BENCHMARK_RESULT_SURFACE_STYLESHEET = f"""
    QTableWidget {{
        border: 1px solid {_BENCHMARK_SURFACE_BORDER};
        border-radius: 4px;
        background-color: #ffffff;
        gridline-color: {_BENCHMARK_SURFACE_GRID};
    }}
    QHeaderView {{
        border: none;
        background: transparent;
    }}
    QHeaderView::section {{
        background-color: {_BENCHMARK_SURFACE_HEADER_BG};
        color: {_BENCHMARK_SURFACE_HEADER_FG};
        border: none;
        border-bottom: 1px solid {_BENCHMARK_SURFACE_BORDER};
        border-right: 1px solid {_BENCHMARK_SURFACE_GRID};
        padding: 4px 6px;
    }}
    QHeaderView::section:last, QHeaderView::section:only-one {{
        border-right: none;
    }}
    QTableCornerButton::section {{
        background-color: {_BENCHMARK_SURFACE_HEADER_BG};
        border: none;
        border-bottom: 1px solid {_BENCHMARK_SURFACE_BORDER};
    }}
"""

# Inside the details tabs the pane already draws the frame, so the widgets in
# it must not draw a second one right next to it.
_BENCHMARK_DETAILS_STYLESHEET = f"""
    QTabWidget::pane {{
        border: 1px solid {_BENCHMARK_SURFACE_BORDER};
        border-radius: 4px;
        background: #ffffff;
        top: -1px;
    }}
    QTabBar::tab {{
        padding: 4px 14px;
        margin-right: 2px;
        border: 1px solid #bbb;
        border-bottom: 2px solid #bbb;
        border-top-left-radius: 4px;
        border-top-right-radius: 4px;
        background: #e8e8e8;
    }}
    QTabBar::tab:selected {{
        background: #ffffff;
        border-bottom-color: #1a73e8;
        color: #0d47a1;
    }}
    QTabBar::tab:hover:!selected {{
        background: #d6e4f0;
    }}
    QTabBar::tab:selected:hover {{
        background: #ffffff;
    }}
    QTableWidget, QPlainTextEdit {{
        border: none;
        border-radius: 0;
        background-color: #ffffff;
        gridline-color: {_BENCHMARK_SURFACE_GRID};
    }}
    QHeaderView {{
        border: none;
        background: transparent;
    }}
    QHeaderView::section {{
        background-color: {_BENCHMARK_SURFACE_HEADER_BG};
        color: {_BENCHMARK_SURFACE_HEADER_FG};
        border: none;
        border-bottom: 1px solid {_BENCHMARK_SURFACE_BORDER};
        border-right: 1px solid {_BENCHMARK_SURFACE_GRID};
        padding: 4px 6px;
    }}
    QHeaderView::section:last, QHeaderView::section:only-one {{
        border-right: none;
    }}
    QTableCornerButton::section {{
        background-color: {_BENCHMARK_SURFACE_HEADER_BG};
        border: none;
        border-bottom: 1px solid {_BENCHMARK_SURFACE_BORDER};
    }}
"""

# The History list's columns. Recorded, Runs, Best RTF and Status never change
# width (`_pin_benchmark_history_columns`); Audio keeps a width of its own and
# Models takes whatever is left, which is where the long text is. Models is
# last, and the other columns are anchored from the left, so the vertical bar
# (shown only while the rows overflow) takes its width from Models alone: with
# Models in the middle the three columns to its right moved by the bar's width
# when the row that outgrew the list arrived.
_BENCHMARK_HISTORY_COLUMNS = (
    "Recorded",
    "Audio",
    "Runs",
    "Best RTF",
    "Status",
    "Models",
)
# The order lives in the tuple above alone; the indexes and the row values
# (`_refresh_benchmark_history_list`) are keyed by these.
_BENCHMARK_HISTORY_RECORDED_COLUMN = _BENCHMARK_HISTORY_COLUMNS.index("Recorded")
_BENCHMARK_HISTORY_AUDIO_COLUMN = _BENCHMARK_HISTORY_COLUMNS.index("Audio")
_BENCHMARK_HISTORY_RUNS_COLUMN = _BENCHMARK_HISTORY_COLUMNS.index("Runs")
_BENCHMARK_HISTORY_BEST_RTF_COLUMN = _BENCHMARK_HISTORY_COLUMNS.index("Best RTF")
_BENCHMARK_HISTORY_STATUS_COLUMN = _BENCHMARK_HISTORY_COLUMNS.index("Status")
_BENCHMARK_HISTORY_MODELS_COLUMN = _BENCHMARK_HISTORY_COLUMNS.index("Models")
_BENCHMARK_HISTORY_AUDIO_CHARACTERS = 24

_BENCHMARK_DETAILS_PAGE_MARGIN_PX = 6
_BENCHMARK_DETAILS_MINIMUM_HEIGHT_PX = 120

_BENCHMARK_RESULT_COLUMNS = (
    "#",
    "Model",
    "Device",
    "Compute",
    "Load",
    "Avg",
    "RTF",
    "Status",
)
_BENCHMARK_RESULT_RUN_ORDER_COLUMN = 0
_BENCHMARK_RESULT_MODEL_COLUMN = 1
_BENCHMARK_RESULT_DEVICE_COLUMN = 2
_BENCHMARK_RESULT_STATUS_COLUMN = len(_BENCHMARK_RESULT_COLUMNS) - 1
# The three columns that show a measured number, and the value behind each of
# them. A case that produced no measurement renders "-" here.
_BENCHMARK_RESULT_NUMBERS: dict[int, Callable[[BenchmarkCase], float]] = {
    4: lambda case: case.load_seconds,
    5: lambda case: case.avg_seconds,
    6: lambda case: case.avg_rtf,
}
_BENCHMARK_SORT_TOOLTIP = "Click to sort; a third click restores the run order."
_BENCHMARK_RTF_TOOLTIP = (
    "Real-time factor is transcription time divided by audio duration. "
    "Lower is faster. An RTF of 0.05 means 3 seconds for 60 seconds of audio. "
    "Initial model load time is separate. A device retry during transcription counts."
)
_BENCHMARK_TIME_TOOLTIPS = {
    "Load": "Initial model load time, excluded from Avg and RTF.",
    "Avg": "Average transcription time per measured run, excluding initial load and warmup.",
    "RTF": _BENCHMARK_RTF_TOOLTIP,
}

# The Run Benchmark window's case list: what the current selection will
# measure, and how far a running benchmark has got through it.
_BENCHMARK_PLAN_COLUMNS = ("#", "Model", "Device", "Compute", "Status")
_BENCHMARK_PLAN_STATUS_COLUMN = len(_BENCHMARK_PLAN_COLUMNS) - 1
# The case table is the part of the Run Benchmark window that takes its
# height: never fewer rows than the minimum (the content scrolls instead), and
# a first window tall enough for the default number when the screen allows.
_BENCHMARK_PLAN_MINIMUM_ROWS = 4
_BENCHMARK_PLAN_DEFAULT_ROWS = 10
_BENCHMARK_PLAN_STATUS_PENDING = "Pending"
# The running case's phase, as its Status cell names it ("Warm-up... 0:12");
# "Running" until the runner's first line about the case says more.
_BENCHMARK_PLAN_PHASE_STARTING = "Running"
_BENCHMARK_RUNNING_TICK_MS = 1000
_BENCHMARK_PLAN_STATUS_FAILED = "Failed"
_BENCHMARK_PLAN_STATUS_SKIPPED = "Skipped"
_BENCHMARK_PROGRESS_BAR_WIDTH_PX = 170
_BENCHMARK_RUN_BUTTON_IDLE_TEXT = "Run Benchmark..."
_BENCHMARK_RUN_BUTTON_BUSY_TEXT = "Show Progress..."
# One caption and one explanation for the tab's and every results window's
# button: both call `_run_benchmark_again`.
_BENCHMARK_RUN_AGAIN_TEXT = "Run Again..."
_BENCHMARK_RUN_AGAIN_TOOLTIP = (
    "Open Run Benchmark with this run's audio file, models and options filled "
    "in. Nothing starts until you click Run Benchmark there."
)
# Both captions of the tab's header button. The width for both is reserved
# once, from `SettingsDialog._reserve_feedback_button_widths`, because only
# there is the button a polished child of the styled dialog: measured right
# after its tab is added it still reports the plain application style's
# width (109 px against the 115 px it renders at), and the reservation
# would then be too small to hold the wider caption.
_BENCHMARK_RUN_BUTTON_TEXTS = (
    _BENCHMARK_RUN_BUTTON_IDLE_TEXT,
    _BENCHMARK_RUN_BUTTON_BUSY_TEXT,
)
# The standard (non-ONNX) device the dialog benchmarks with. One constant so
# the planned case list cannot describe a different run from the one that
# `_run_local_benchmark` starts.
_BENCHMARK_STANDARD_DEVICE = "auto"
_BENCHMARK_CASE_PROGRESS_PATTERN = re.compile(r"^\[Case (\d+)/(\d+)\]")
# The lines `local_benchmark` writes inside one case (`_run_case`,
# `_run_onnx_case`): every runtime loads, may warm up, then runs n times.
_BENCHMARK_LOADING_PROGRESS_PREFIX = "Loading "
_BENCHMARK_WARMUP_PROGRESS_PATTERN = re.compile(r"^\[\d+/\d+\] Warmup transcription")
_BENCHMARK_RUN_PROGRESS_PATTERN = re.compile(r"^\[\d+/\d+\] .+: run (\d+)/(\d+)\.\.\.$")


class _BenchmarkOptionScope(NamedTuple):
    """One Run option that reaches only some runtimes, and its note.

    `about` is what the option does; `unused` is why no selected model uses
    it, shown with the control disabled. `others`, when set, says what the
    runtimes the option does not reach do instead; it ends `unused` and is
    added when only some selected models are affected.
    """

    control: QtWidgets.QWidget
    note: QtWidgets.QLabel
    about: str
    unused: str
    others: str = ""


def _benchmark_elapsed_text(elapsed_seconds: float) -> str:
    seconds = int(max(0.0, elapsed_seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _benchmark_running_text(phase: str, elapsed_seconds: float) -> str:
    """The running case's Status cell: "Run 2 of 3... 1:05" once it has a count."""
    if int(max(0.0, elapsed_seconds)) <= 0:
        return f"{phase}..."
    return f"{phase}... {_benchmark_elapsed_text(elapsed_seconds)}"


def _benchmark_progress_phase(text: str) -> str | None:
    """The phase a progress line inside a case announces, if it is one."""
    line = str(text or "")
    if line.startswith(_BENCHMARK_LOADING_PROGRESS_PREFIX):
        return "Loading model"
    if _BENCHMARK_WARMUP_PROGRESS_PATTERN.match(line):
        return "Warm-up"
    match = _BENCHMARK_RUN_PROGRESS_PATTERN.match(line)
    if match is not None:
        return f"Run {match.group(1)} of {match.group(2)}"
    return None


def _benchmark_plan_done_status(case: BenchmarkCase) -> str:
    """A finished case's Status in the case list: "Done (RTF 0.05)", plus
    any explicit choice the runtime did not honour, in words; a failed case
    says why on one line (the cell's tooltip and the Results table's Status
    column hold the reason whole)."""
    if case.error is not None:
        reason = " ".join(case.error.split())
        return (
            f"{_BENCHMARK_PLAN_STATUS_FAILED}: {reason}"
            if reason
            else _BENCHMARK_PLAN_STATUS_FAILED
        )
    status = f"Done (RTF {_format_number(case.avg_rtf)})"
    note = benchmark_request_note(case)
    return f"{status}, {note}" if note else status


def _benchmark_progress_case_index(text: str) -> int | None:
    """The 1-based case index in a `[Case i/N] ...` progress line, if any.

    The runner already announces every case it starts this way, so the case
    list reads that instead of the run needing a second kind of event.
    """
    match = _BENCHMARK_CASE_PROGRESS_PATTERN.match(str(text or ""))
    return int(match.group(1)) if match is not None else None


_BENCHMARK_DEVICE_COLUMN_TOOLTIP = (
    "The device the runtime actually used. Where an explicit choice was not "
    "honoured, the Status tooltip says so. Older stored results show only "
    "what they stored, which for faster-whisper may be 'auto'."
)


def _benchmark_result_row_values(index: int, case: BenchmarkCase) -> list[str]:
    """The displayed cells of one results row, `index` being its run order."""
    return [
        str(index + 1),
        case.model,
        # One value each, never "requested -> used": the columns size to
        # their headers, and a longer value arriving mid-run took the room
        # from the model names (`benchmark_request_note` says the rest).
        case.device,
        benchmark_compute_type_label(case.requested_compute_type, case.compute_type)
        if case.error is None or case.compute_type
        else "",
        _format_seconds(case.load_seconds),
        _format_seconds(case.avg_seconds),
        _format_number(case.avg_rtf),
        "OK" if case.error is None else "Error",
    ]


def _benchmark_result_order(
    cases: list[BenchmarkCase],
    sort_state: tuple[int, QtCore.Qt.SortOrder] | None,
) -> list[int]:
    """Run-order indexes of `cases`, in the order the table must show them.

    `sorted` is stable and the input is the run order, so ties keep it.

    The numeric columns must not use `reverse=True`: that would pull the rows
    with no measurement (`-`, an error case or an unfinished one) to the
    front, and those belong last whichever direction the user asked for. Their
    descending pass negates the finite value instead, which leaves the
    non-finite group's rank where the ascending pass put it.
    """
    order = list(range(len(cases)))
    if sort_state is None:
        return order
    column, direction = sort_state
    descending = direction == QtCore.Qt.DescendingOrder
    number_of = _BENCHMARK_RESULT_NUMBERS.get(column)
    if number_of is not None:

        def numeric_key(index: int) -> tuple[int, float]:
            value = number_of(cases[index])
            if not math.isfinite(value):
                return (1, 0.0)
            return (0, -value if descending else value)

        return sorted(order, key=numeric_key)
    if column == _BENCHMARK_RESULT_RUN_ORDER_COLUMN:
        return sorted(order, reverse=descending)
    return sorted(
        order,
        key=lambda index: _benchmark_result_row_values(index, cases[index])[
            column
        ].casefold(),
        reverse=descending,
    )


def _next_benchmark_sort_state(
    current: tuple[int, QtCore.Qt.SortOrder] | None,
    column: int,
) -> tuple[int, QtCore.Qt.SortOrder] | None:
    """Three states per column: ascending, descending, back to the run order."""
    if current is None or current[0] != column:
        return (column, QtCore.Qt.AscendingOrder)
    if current[1] == QtCore.Qt.AscendingOrder:
        return (column, QtCore.Qt.DescendingOrder)
    return None


def _details_page(content: QtWidgets.QWidget) -> QtWidgets.QWidget:
    """Wrap tab content so it does not sit flush against the pane border."""
    page = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(page)
    layout.setContentsMargins(
        _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
        _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
        _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
        _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
    )
    layout.setSpacing(0)
    layout.addWidget(content)
    return page


def _keep_vertical_scrollbar_beside_rows(table: QtWidgets.QTableView) -> None:
    """Start the table's vertical bar under its header, beside the rows.

    Qt lays the bar out beside the header and the rows together: in the
    Cases table it started 33 px above the first row, next to the column
    titles, and read as a bar that belonged to something else. A widget the
    height of the header, painted like it, now sits above the bar; it exists
    only while the bar does (it lives in the bar's own container).
    """
    header = table.horizontalHeader()
    cap = QtWidgets.QWidget()
    cap.setObjectName("benchmarkScrollBarHeaderCap")
    cap.setAttribute(QtCore.Qt.WA_StyledBackground, True)
    cap.setStyleSheet(
        f"QWidget#benchmarkScrollBarHeaderCap {{"
        f" background-color: {_BENCHMARK_SURFACE_HEADER_BG};"
        f" border-bottom: 1px solid {_BENCHMARK_SURFACE_BORDER}; }}"
    )

    def match_header() -> None:
        # The header still signals while its table is torn down, after one
        # of the two C++ objects is gone (a RuntimeError at test teardown).
        if shiboken6.isValid(header) and shiboken6.isValid(cap):
            cap.setFixedHeight(header.sizeHint().height())

    match_header()
    header.geometriesChanged.connect(match_header)
    table.addScrollBarWidget(cap, QtCore.Qt.AlignTop)


class _MinimumPreferringTable(QtWidgets.QTableWidget):
    """A table whose preferred height is its minimum height.

    It sits in a scroll area whose content is never shorter than the content's
    preferred height, so a table that preferred more would make the window
    scroll before the table gave up a single row. With this the table takes
    whatever height the window has to spare (its size policy is Expanding) and
    the scroll bar appears only once it is down to its minimum.
    """

    def sizeHint(self) -> QtCore.QSize:
        hint = super().sizeHint()
        return QtCore.QSize(hint.width(), self.minimumHeight())


def _benchmark_plan_sequence(
    planned: list[PlannedBenchmarkCase],
) -> tuple[tuple[str, str, str], ...]:
    """What identifies a plan: its cases in order, not their statuses."""
    return tuple(
        (case.model, case.device_target, case.display_compute_type) for case in planned
    )


def _benchmark_models_label(entry: BenchmarkHistoryEntry) -> tuple[str, str]:
    """The History row's Models cell and its tooltip.

    The models the run measured, once each in run order ("12 models: tiny,
    base, ..."), so a canceled run does not claim the models it never reached;
    a run with no stored case falls back to the models it was started with.
    The cell shows the whole sentence and the table elides it at the column's
    width, which keeps the count in view; the tooltip lists one model per line.
    """
    names = list(dict.fromkeys(case.model for case in entry.cases if case.model))
    names = names or [name for name in entry.options.model_names if name]
    if not names:
        return "-", "-"
    count = f"{len(names)} model{'' if len(names) == 1 else 's'}"
    return f"{count}: {', '.join(names)}", f"{count}:\n" + "\n".join(names)


def _export_destination_stamp(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        getattr(info, "st_birthtime_ns", info.st_ctime_ns),
    )


def _benchmark_created_label(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        # `astimezone` raises OSError for any stamp the C library's
        # `localtime` refuses (on Windows everything before 1970 and past
        # 3001) and OverflowError when the epoch seconds do not fit
        # `time_t`; a hand-edited stamp there is shown as is rather than
        # keeping the dialog from being built.
        return str(value or "-")


class _RowToggleListWidget(QtWidgets.QListWidget):
    """A checkable list whose rows toggle on a click anywhere on the row.

    The item delegate toggles a row only when the click lands on its check
    indicator, and this list has no selection to make the rest of the row
    do anything. A click whose press and release both lie off the indicator
    toggles the row here; one on the indicator is left to the delegate, so a
    click is never counted twice (which would leave the row as it was).
    """

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._pressed_item: QtWidgets.QListWidgetItem | None = None

    def _on_indicator(
        self, item: QtWidgets.QListWidgetItem, point: QtCore.QPoint
    ) -> bool:
        option = QtWidgets.QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = self.visualRect(self.indexFromItem(item))
        option.features |= QtWidgets.QStyleOptionViewItem.HasCheckIndicator
        indicator = self.style().subElementRect(
            QtWidgets.QStyle.SE_ItemViewItemCheckIndicator, option, self
        )
        return indicator.contains(point)

    def _toggleable_item_off_indicator(
        self, event: QtGui.QMouseEvent
    ) -> QtWidgets.QListWidgetItem | None:
        point = event.position().toPoint()
        item = self.itemAt(point)
        if (
            item is None
            or event.button() != QtCore.Qt.LeftButton
            or not item.flags() & QtCore.Qt.ItemIsUserCheckable
            or not item.flags() & QtCore.Qt.ItemIsEnabled
            or self._on_indicator(item, point)
        ):
            return None
        return item

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self._pressed_item = self._toggleable_item_off_indicator(event)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        pressed, self._pressed_item = self._pressed_item, None
        released = self._toggleable_item_off_indicator(event)
        super().mouseReleaseEvent(event)
        if pressed is not None and pressed is released:
            released.setCheckState(
                QtCore.Qt.Unchecked
                if released.checkState() == QtCore.Qt.Checked
                else QtCore.Qt.Checked
            )


class _BenchmarkHistoryTable(QtWidgets.QTableWidget):
    """Column-based benchmark history with small QListWidget compatibility.

    A few existing integration seams refer to the widget as
    ``benchmark_history_list``.  Keeping the attribute and these tiny aliases
    avoids needless churn while the visible control is now a proper table.
    """

    def count(self) -> int:
        return self.rowCount()

    def item(
        self,
        row: int,
        column: int = 0,
    ) -> QtWidgets.QTableWidgetItem | None:
        return super().item(row, column)

    def setCurrentRow(self, row: int) -> None:
        if row < 0:
            self.clearSelection()
            return
        self.selectRow(row)
        first = super().item(row, 0)
        if first is not None:
            self.setCurrentItem(first)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        # Enter activates the current row and ends there. Qt's view emits
        # `activated` and then ignores the key, which hands it to the dialog,
        # and a dialog presses its default button on Enter.
        if (
            event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter)
            and self.currentIndex().isValid()
        ):
            self.activated.emit(self.currentIndex())
            event.accept()
            return
        super().keyPressEvent(event)


_TRANSCRIPT_CHECK_COLUMN = 6
_TRANSCRIPT_CHECK_SIZE = 16
_TRANSCRIPT_CHECK_GUTTER = 28


def _draw_transcript_check(
    painter: QtGui.QPainter,
    rect: QtCore.QRect,
    state: QtCore.Qt.CheckState,
    enabled: bool,
) -> None:
    center = rect.center()
    box = QtCore.QRect(0, 0, _TRANSCRIPT_CHECK_SIZE, _TRANSCRIPT_CHECK_SIZE)
    box.moveCenter(center)
    ink = QtGui.QColor("#33415c" if enabled else "#68778c")
    paper = QtGui.QColor("#ffffff")
    painter.save()
    # The white rim is visible against the native blue selection. The dark
    # stroke stays visible where the rim blends into a light row background.
    painter.fillRect(box, paper)
    painter.fillRect(box.adjusted(1, 1, -1, -1), ink)
    painter.fillRect(box.adjusted(2, 2, -2, -2), paper)
    painter.setRenderHint(QtGui.QPainter.Antialiasing)
    pen = QtGui.QPen(ink, 2)
    pen.setCapStyle(QtCore.Qt.RoundCap)
    painter.setPen(pen)
    if state == QtCore.Qt.Checked:
        painter.drawPolyline(
            QtGui.QPolygon(
                [
                    center + QtCore.QPoint(dx, dy)
                    for dx, dy in [(-4, 0), (-1, 3), (5, -4)]
                ]
            )
        )
    elif state == QtCore.Qt.PartiallyChecked or not enabled:
        painter.drawLine(center + QtCore.QPoint(-4, 0), center + QtCore.QPoint(4, 0))
    painter.restore()


class _TranscriptCheckDelegate(QtWidgets.QStyledItemDelegate):
    """Keep the table style for the cell, and paint the check indication ourselves."""

    def paint(self, painter, option, index) -> None:
        option = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        option.features &= ~QtWidgets.QStyleOptionViewItem.HasCheckIndicator
        style = option.widget.style()
        style.drawControl(
            QtWidgets.QStyle.CE_ItemViewItem, option, painter, option.widget
        )
        _draw_transcript_check(
            painter,
            option.rect,
            option.checkState,
            bool(index.flags() & QtCore.Qt.ItemIsUserCheckable),
        )

    def editorEvent(self, _event, _model, _option, _index) -> bool:
        # Mouse and keyboard batches belong to the view.
        return False


class _TranscriptHeaderCheckBox(QtWidgets.QCheckBox):
    focused = QtCore.Signal()

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:
        super().focusInEvent(event)
        self.focused.emit()

    def nextCheckState(self) -> None:
        self.setCheckState(
            QtCore.Qt.Unchecked
            if self.checkState() == QtCore.Qt.Checked
            else QtCore.Qt.Checked
        )

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        _draw_transcript_check(
            painter, self.rect(), self.checkState(), self.isEnabled()
        )
        if self.hasFocus():
            option = QtWidgets.QStyleOptionFocusRect()
            option.initFrom(self)
            option.rect = self.rect().adjusted(2, 2, -2, -2)
            self.style().drawPrimitive(
                QtWidgets.QStyle.PE_FrameFocusRect, option, painter, self
            )

    def hitButton(self, pos: QtCore.QPoint) -> bool:
        return self.rect().contains(pos)


class _TranscriptsTable(QtWidgets.QTableWidget):
    """Independent row navigation and check states for transcript comparison."""

    checks_changed = QtCore.Signal()

    def __init__(self) -> None:
        super().__init__(0, _TRANSCRIPT_CHECK_COLUMN + 1)
        self.setItemDelegateForColumn(
            _TRANSCRIPT_CHECK_COLUMN, _TranscriptCheckDelegate(self)
        )
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.setHorizontalHeaderLabels(
            ["Model", "Device", "Run", "Consistency", "Words", "Preview", ""]
        )
        header = self.horizontalHeader()
        header.moveSection(header.visualIndex(_TRANSCRIPT_CHECK_COLUMN), 0)
        header.setSectionResizeMode(
            _TRANSCRIPT_CHECK_COLUMN, QtWidgets.QHeaderView.Fixed
        )
        header.resizeSection(_TRANSCRIPT_CHECK_COLUMN, _TRANSCRIPT_CHECK_GUTTER)
        self.header_check = _TranscriptHeaderCheckBox(header.viewport())
        self.header_check.setTristate(True)
        self.header_check.setAccessibleName("Select all transcripts")
        self.header_check.setToolTip("Select or clear every transcript in this list.")
        self.header_check.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setTabOrder(self.header_check, self)
        self.header_check.clicked.connect(self._toggle_all)
        self.header_check.focused.connect(
            lambda: self.horizontalScrollBar().setValue(0)
        )
        header.geometriesChanged.connect(self._place_header_check)
        self.horizontalScrollBar().valueChanged.connect(self._place_header_check)
        self.itemChanged.connect(self._on_item_changed)
        self.check_anchor: str | None = None
        self._pressed_box = QtCore.QModelIndex()

    def _place_header_check(self) -> None:
        header = self.horizontalHeader()
        self.header_check.setGeometry(
            header.sectionViewportPosition(_TRANSCRIPT_CHECK_COLUMN),
            0,
            header.sectionSize(_TRANSCRIPT_CHECK_COLUMN),
            header.height(),
        )

    def _on_item_changed(self, item: QtWidgets.QTableWidgetItem) -> None:
        if item.column() == _TRANSCRIPT_CHECK_COLUMN:
            self.checks_changed.emit()

    def check_item(self, row: int) -> QtWidgets.QTableWidgetItem | None:
        item = self.item(row, _TRANSCRIPT_CHECK_COLUMN)
        if item is not None and item.flags() & QtCore.Qt.ItemIsUserCheckable:
            return item
        return None

    def _toggle_all(self) -> None:
        self._set_checks(range(self.rowCount()), self.header_check.checkState())

    def _set_checks(self, rows, state: QtCore.Qt.CheckState) -> None:
        changed = False
        with QtCore.QSignalBlocker(self):
            for row in rows:
                item = self.check_item(row)
                if item is not None and item.checkState() != state:
                    item.setCheckState(state)
                    changed = True
        if changed:
            self.checks_changed.emit()

    def _check_index_at(self, event: QtGui.QMouseEvent) -> QtCore.QModelIndex:
        index = self.indexAt(event.position().toPoint())
        if (
            event.button() == QtCore.Qt.LeftButton
            and index.column() == _TRANSCRIPT_CHECK_COLUMN
            and self.check_item(index.row()) is not None
        ):
            return index
        return QtCore.QModelIndex()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self._pressed_box = self._check_index_at(event)
        if self._pressed_box.isValid():
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        pressed = self._pressed_box
        self._pressed_box = QtCore.QModelIndex()
        if not pressed.isValid():
            super().mouseReleaseEvent(event)
            return
        if pressed == self._check_index_at(event):
            row = pressed.row()
            state = _opposite_check_state(self.check_item(row))
            anchor = row
            if event.modifiers() & QtCore.Qt.ShiftModifier:
                for candidate in range(self.rowCount()):
                    if (
                        self.check_anchor is not None
                        and self._row_key(candidate) == self.check_anchor
                    ):
                        anchor = candidate
                        break
            self.check_anchor = self._row_key(row)
            self.setCurrentCell(row, 0)
            self._set_checks(range(min(anchor, row), max(anchor, row) + 1), state)
        event.accept()

    def _row_key(self, row: int) -> str | None:
        item = self.item(row, 0)
        return item.data(QtCore.Qt.UserRole + 2) if item is not None else None

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        row = self.currentRow()
        if (
            event.key() in (QtCore.Qt.Key_Space, QtCore.Qt.Key_Select)
            and event.modifiers() == QtCore.Qt.NoModifier
            and row >= 0
        ):
            selected = sorted(
                index.row() for index in self.selectionModel().selectedRows()
            )
            self._set_checks(
                selected or [row], _opposite_check_state(self.check_item(row))
            )
            event.accept()
            return
        super().keyPressEvent(event)


def _opposite_check_state(
    item: QtWidgets.QTableWidgetItem | None,
) -> QtCore.Qt.CheckState:
    if item is not None and item.checkState() == QtCore.Qt.Checked:
        return QtCore.Qt.Unchecked
    return QtCore.Qt.Checked


_ZERO_WIDTH_SPACE = "\u200b"
# Where a value may break besides a space: after a path or name separator.
_BREAK_AFTER_CHARACTERS = frozenset("\\/_.-:")
# A stretch longer than this with no break opportunity gets one every
# `_UNBROKEN_STRETCH_STEP` characters (a hash, a run of letters).
_UNBROKEN_STRETCH_LIMIT = 24
_UNBROKEN_STRETCH_STEP = 12


def _marked_token(token: str) -> str:
    """*token* with a zero-width space after each separator and every
    `_UNBROKEN_STRETCH_STEP` characters of a longer stretch without one."""
    marked = "".join(
        f"{char}{_ZERO_WIDTH_SPACE}"
        if char in _BREAK_AFTER_CHARACTERS and index < len(token) - 1
        else char
        for index, char in enumerate(token)
    )
    return _ZERO_WIDTH_SPACE.join(
        _ZERO_WIDTH_SPACE.join(
            piece[start : start + _UNBROKEN_STRETCH_STEP]
            for start in range(0, len(piece), _UNBROKEN_STRETCH_STEP)
        )
        if len(piece) > _UNBROKEN_STRETCH_LIMIT
        else piece
        for piece in marked.split(_ZERO_WIDTH_SPACE)
    )


def _breakable_display_text(text: str, too_wide: Callable[[str], bool]) -> str:
    """*text* with extra break opportunities inside the tokens that need them.

    Qt wraps a cell only where a line may break, and a path has no space: the
    Audio value of a stored run read "C:" and then a clipped rest. Only a
    whitespace-delimited token *too_wide* says cannot fit a line of its own
    is marked (`_marked_token`); every other token stays whole and moves to
    the next line like a word, so "6.12.0" is never torn at a dot. Only the
    drawing uses this; the item keeps the value, so copying gives it exactly.
    """
    return "".join(
        _marked_token(piece)
        if piece and not piece.isspace() and too_wide(piece)
        else piece
        for piece in re.split(r"(\s+)", text)
    )


class _BreakableTextDelegate(QtWidgets.QStyledItemDelegate):
    """Draws and measures a cell with `_breakable_display_text`.

    A token is too wide when it is wider than the width the style lays the
    cell's text out in: the item's text rectangle, which carries the
    stylesheet's padding, less the text margin Qt's item drawing keeps on
    each side (`PM_FocusFrameHMargin` + 1). The view passes the column's
    width both when it asks for the row height and when it paints, so both
    take the same decision. The item's own text stays the value, so nothing
    read from the table (a copy, a test, a screen reader) ever carries a
    zero-width space.
    """

    def initStyleOption(
        self,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex,
    ) -> None:
        super().initStyleOption(option, index)
        widget = option.widget
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        text_rect = style.subElementRect(
            QtWidgets.QStyle.SE_ItemViewItemText, option, widget
        )
        margin = style.pixelMetric(QtWidgets.QStyle.PM_FocusFrameHMargin, None, widget)
        available = text_rect.width() - 2 * (margin + 1)
        if available <= 0:
            return
        metrics = QtGui.QFontMetricsF(option.font)
        option.text = _breakable_display_text(
            option.text, lambda token: metrics.horizontalAdvance(token) > available
        )


class _BenchmarkDetailsView(QtWidgets.QTabWidget):
    """Rendered benchmark context and clickable per-run transcripts."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._plain_text = ""
        self.setStyleSheet(_BENCHMARK_DETAILS_STYLESHEET)
        self.setDocumentMode(False)

        self.overview_table = QtWidgets.QTableWidget(0, 2)
        self.overview_table.setHorizontalHeaderLabels(["Field", "Value"])
        self._configure_table(self.overview_table)
        self.overview_table.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.ResizeToContents
        )
        self.overview_table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.Stretch
        )
        # Every value whole: a long one wraps and its row grows, and re-wraps
        # when the window is resized. A one-line row cut "Frameworks" to its
        # first 1100 px and left the rest to the tooltip.
        self.overview_table.setWordWrap(True)
        self.overview_table.setTextElideMode(QtCore.Qt.ElideNone)
        # A value without spaces (a path) breaks after its separators too.
        self.overview_table.setItemDelegateForColumn(
            1, _BreakableTextDelegate(self.overview_table)
        )
        self.overview_table.verticalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeToContents
        )
        # Values can be selected and copied (Ctrl+C or the context menu).
        self.overview_table.setSelectionMode(
            QtWidgets.QAbstractItemView.ExtendedSelection
        )
        self.overview_table.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectItems
        )
        copy_action = QtGui.QAction("Copy", self.overview_table)
        copy_action.setShortcut(QtGui.QKeySequence.Copy)
        copy_action.setShortcutContext(QtCore.Qt.WidgetShortcut)
        copy_action.triggered.connect(self.copy_selected_overview)
        self.overview_table.addAction(copy_action)
        self.overview_table.setContextMenuPolicy(QtCore.Qt.ActionsContextMenu)
        self.addTab(_details_page(self.overview_table), "Details")

        transcript_page = QtWidgets.QWidget()
        transcript_layout = QtWidgets.QVBoxLayout(transcript_page)
        transcript_layout.setContentsMargins(
            _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
            _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
            _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
            _BENCHMARK_DETAILS_PAGE_MARGIN_PX,
        )
        transcript_layout.setSpacing(6)
        transcript_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        transcript_splitter.setChildrenCollapsible(False)

        self.transcripts_table = _TranscriptsTable()
        self._configure_table(self.transcripts_table)
        transcript_header = self.transcripts_table.horizontalHeader()
        for column in range(5):
            transcript_header.setSectionResizeMode(
                column, QtWidgets.QHeaderView.ResizeToContents
            )
        transcript_header.setSectionResizeMode(5, QtWidgets.QHeaderView.Stretch)
        self.transcripts_table.currentCellChanged.connect(
            self._show_selected_transcript
        )
        # The keys of the ticked rows, in the order they were ticked: the
        # comparison's columns follow it and its first entry is the baseline.
        self._compare_order: list[str] = []
        self._building_transcript_rows = False
        self.transcripts_table.checks_changed.connect(
            self._on_transcript_checks_changed
        )
        transcript_splitter.addWidget(self.transcripts_table)

        self.transcript_text = QtWidgets.QPlainTextEdit()
        self.transcript_text.setReadOnly(True)
        self.transcript_text.setPlaceholderText(
            "Select a model run above to inspect its complete transcript."
        )
        transcript_splitter.addWidget(self.transcript_text)
        transcript_splitter.setSizes([150, 130])
        transcript_layout.addWidget(transcript_splitter)

        # Compare and its hint belong to this view (its ticks, its window)
        # but sit in the owner's action row under the results, beside the
        # other buttons that act on the shown run (`add_compare_controls`).
        # Always there and as wide as its widest label, so a tick moves
        # nothing; the hint, which takes the row's spare width and elides,
        # says what the button needs while it is disabled.
        # Children of this view until placed, so they die with it; hidden,
        # so an owner that places none never shows them at its corner.
        self.compare_button = QtWidgets.QPushButton(self)
        self.compare_button.clicked.connect(self.open_transcript_comparison)
        self.compare_button.hide()
        self.compare_hint = ElidingLabel(parent=self)
        self.compare_hint.hide()
        # Its width is reserved again when the owner's style sheet or font
        # reaches it (`eventFilter`): the Settings dialog's padding made
        # "Compare (13)..." 6 px wider than the width reserved before.
        self.compare_button.installEventFilter(self)
        self._compare_button_digits = 0
        self._compare_markable = 0
        self.compare_window: TranscriptCompareWindow | None = None
        self._compare_owner: QtWidgets.QWidget | None = None
        # Which run the rows show (`_show_run`): a compare window belongs to
        # one run and closes when another is shown.
        self._run_identity: str | None = None
        self._run_title = ""
        self._update_transcript_comparison()
        self.addTab(transcript_page, "Transcripts")

    @staticmethod
    def _configure_table(table: QtWidgets.QTableWidget) -> None:
        table.verticalHeader().setVisible(False)
        # Tab moves on: cell-by-cell navigation trapped the keyboard in
        # every benchmark table (see the history table below).
        table.setTabKeyNavigation(False)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        table.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        table.setFrameShape(QtWidgets.QFrame.NoFrame)
        # The surrounding tab pane draws the frame for these tables; the view's
        # own stylesheet is inherited from the details view.

    def toPlainText(self) -> str:
        """Compatibility accessor for tests and older dialog integrations."""
        return self._plain_text

    def setPlainText(self, text: str) -> None:
        """Show an interim status before a complete entry is available."""
        self._show_run(None, "")
        self._plain_text = str(text or "")
        self._set_overview_rows(
            [("Status", self._plain_text or "No benchmark loaded.")]
        )
        self._set_transcript_rows([])

    def clear(self) -> None:
        self._show_run(None, "")
        self._plain_text = ""
        self.overview_table.setRowCount(0)
        self._set_transcript_rows([])

    def show_empty_state(self, text: str) -> None:
        """Say what to do on a tab that has nothing to show yet.

        A placeholder, not a result: `toPlainText()` stays empty, so nothing
        that reads the loaded summary mistakes it for one.
        """
        self._show_run(None, "")
        self._plain_text = ""
        self._set_overview_rows([("Status", text)])
        self._set_transcript_rows([])

    def set_entry(self, entry: BenchmarkHistoryEntry) -> None:
        self._show_run(entry.created_at, _benchmark_results_window_title(entry))
        self._plain_text = entry.summary
        options = entry.options
        rows: list[tuple[str, object]] = [
            ("Status", _benchmark_status_text(entry.status)),
            # The History list's format and clock, not the stored UTC stamp.
            ("Recorded", _benchmark_created_label(entry.created_at)),
            ("Audio", options.audio_path or options.audio_name or "-"),
            ("Models", ", ".join(options.model_names) or "-"),
            ("Runs per model/device", options.runs),
            ("Language", options.language),
            ("Warmup", "Enabled" if options.warmup else "Disabled"),
            ("Beam size", options.beam_size),
            ("VAD requested", "Yes" if options.vad_filter else "No"),
            ("Standard device", options.device),
            ("ONNX targets", ", ".join(options.webgpu_devices) or "-"),
        ]
        for name, value in entry.environment.summary_details(
            benchmark_run_cpu_clock(entry.cases)
        ).items():
            if name == "Frameworks":
                # One row per kind, so each reads at a glance.
                rows.extend(framework_groups(entry.environment.frameworks))
            elif name == "GPU" and entry.environment.gpu_adapters:
                rows.extend(("GPU", adapter) for adapter in value)
            elif value not in (None, "", [], {}):
                rows.append((name, value))
        self._set_overview_rows(rows)
        self._set_transcript_rows(entry.cases)

    def set_live_results(self, summary: str, cases: list[BenchmarkCase]) -> None:
        """Render completed cases while the remaining benchmark is running."""
        self._show_run(_LIVE_RUN, "Benchmark running")
        self._plain_text = str(summary or "")
        self._set_overview_rows(
            [
                ("Status", "Running"),
                ("Completed cases", len(cases)),
                (
                    "Transcripts",
                    "Each finished case's transcript appears on the Transcripts tab.",
                ),
            ]
        )
        self._set_transcript_rows(cases)

    def show_without_results(self, status: str, result: str, summary: str) -> None:
        """A run that ended with no case to show: its status and why.

        One row each, never the text summary itself: that is many lines, and
        a table cell shows the first ("No benchmark results available.").
        `toPlainText()` still returns the summary.
        """
        self._show_run(None, "")
        self._plain_text = str(summary or "")
        self._set_overview_rows([("Status", status), ("Result", result)])
        self._set_transcript_rows([])

    def _set_overview_rows(self, rows: list[tuple[str, object]]) -> None:
        self.overview_table.setRowCount(len(rows))
        for row, (name, value) in enumerate(rows):
            self.overview_table.setItem(row, 0, QtWidgets.QTableWidgetItem(str(name)))
            if isinstance(value, (list, tuple)):
                display = ", ".join(str(item) for item in value)
            else:
                display = str(value)
            self.overview_table.setItem(row, 1, QtWidgets.QTableWidgetItem(display))

    def copy_selected_overview(self) -> None:
        """Copy the selected Details cells: a row's cells by tab, rows by line."""
        table = self.overview_table
        cells: dict[int, dict[int, str]] = {}
        for index in table.selectedIndexes():
            cells.setdefault(index.row(), {})[index.column()] = str(index.data() or "")
        if not cells:
            return
        copy_text(
            "\n".join(
                "\t".join(cells[row][column] for column in sorted(cells[row]))
                for row in sorted(cells)
            )
        )

    def _set_transcript_rows(self, cases: list[BenchmarkCase]) -> None:
        transcript_rows: list[
            tuple[BenchmarkCase, BenchmarkRun | None, str, str, int]
        ] = []
        for case_index, case in enumerate(cases):
            if not case.runs:
                # A failed case gets a row too, so the list says why it has
                # no transcript to read or compare.
                transcript_rows.append((case, None, "", "Failed", case_index))
                continue
            texts = [
                run.transcript if run.transcript.strip() else "" for run in case.runs
            ]
            reference = texts[0]
            all_identical = bool(reference) and all(text == reference for text in texts)
            for run, text in zip(case.runs, texts, strict=True):
                if not text:
                    consistency = "No text"
                elif run.run_index == case.runs[0].run_index:
                    consistency = (
                        "Reference · all identical"
                        if all_identical and len(case.runs) > 1
                        else "Reference"
                    )
                elif text == reference:
                    consistency = "Identical to run 1"
                else:
                    consistency = "Differs from run 1"
                transcript_rows.append((case, run, text, consistency, case_index))

        # What the reader is looking at, before the table is rebuilt. While a
        # benchmark runs this method is called once per finished case, and
        # jumping back to row 0 each time took the transcript pane away from
        # whoever was reading a later run -- as often as a case completes.
        previous_row = self.transcripts_table.currentRow()
        previous_item = (
            self.transcripts_table.item(previous_row, 0) if previous_row >= 0 else None
        )
        previous_identity = (
            str(previous_item.data(QtCore.Qt.UserRole + 1) or "")
            if previous_item is not None
            else ""
        )
        previous_key = (
            str(previous_item.data(QtCore.Qt.UserRole + 2) or "")
            if previous_item is not None
            else ""
        )
        previous_scroll = self.transcripts_table.verticalScrollBar().value()
        # A tick survives a rebuild while its row still shows the same text:
        # a live run rebuilds the list per finished case, and its finish
        # loads the stored entry, whose rows carry the same keys.
        ticked = self._ticked_transcripts()

        self._building_transcript_rows = True
        self.transcripts_table._pressed_box = QtCore.QModelIndex()
        self.transcripts_table.setRowCount(len(transcript_rows))
        for row, (case, run, transcript, consistency, case_index) in enumerate(
            transcript_rows
        ):
            preview = " ".join(transcript.split())
            if len(preview) > 140:
                preview = f"{preview[:137].rstrip()}..."
            if run is None:
                reason = " ".join(str(case.error or "no run finished").split())
                preview = f"Failed: {reason}"
            note = benchmark_request_note(case)
            device = f"{case.device} ({note})" if note else case.device
            values = [
                case.model,
                device,
                str(run.run_index) if run is not None else "-",
                consistency,
                str(run.transcript_words) if run is not None else "-",
                preview or _BENCHMARK_NO_TRANSCRIPT_TEXT,
            ]
            for column, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 0:
                    item.setData(QtCore.Qt.UserRole, transcript)
                    label = f"{case.model} · {device}"
                    if run is not None:
                        label = f"{label} · run {run.run_index}"
                    item.setData(QtCore.Qt.UserRole + 1, label)
                    # The selection key, which the label alone cannot be:
                    # `case.device` is the device the runtime *resolved*, so on
                    # a machine with no usable GPU the webgpu and dml targets
                    # of one model both come back as `cpu` and produce two
                    # cases whose rows are identical in every visible column.
                    key = f"{case_index}\x1f{label}"
                    item.setData(QtCore.Qt.UserRole + 2, key)
                    item.setFlags(item.flags() & ~QtCore.Qt.ItemIsUserCheckable)
                    if transcript:
                        item.setData(
                            _TRANSCRIPT_FIGURES_ROLE, _benchmark_run_figures(run)
                        )
                if column == 3:
                    if consistency.startswith("Differs"):
                        item.setBackground(QtGui.QColor("#fff4cc"))
                    elif not transcript:
                        item.setForeground(QtGui.QColor("#6b7280"))
                    else:
                        item.setBackground(QtGui.QColor("#e8f5e9"))
                self.transcripts_table.setItem(row, column, item)
            box = QtWidgets.QTableWidgetItem()
            if transcript:
                box.setCheckState(
                    QtCore.Qt.Checked
                    if ticked.get(key) == transcript
                    else QtCore.Qt.Unchecked
                )
                box.setData(QtCore.Qt.AccessibleTextRole, f"Compare {label}")
            else:
                box.setFlags(box.flags() & ~QtCore.Qt.ItemIsUserCheckable)
                box.setToolTip(values[5])
                box.setData(QtCore.Qt.AccessibleTextRole, values[5])
            self.transcripts_table.setItem(row, _TRANSCRIPT_CHECK_COLUMN, box)
        self._building_transcript_rows = False
        self._on_transcript_checks_changed()

        if transcript_rows:
            # Identity, not row index: a finished case can insert rows above
            # the selected one, so the same index is a different transcript.
            # The unique key is tried first and the visible label second, which
            # is what lets the selection follow a row that moved *and* stay on
            # the right one of two rows that look alike.
            restored = self._transcript_row_for(QtCore.Qt.UserRole + 2, previous_key)
            if restored < 0:
                restored = self._transcript_row_for(
                    QtCore.Qt.UserRole + 1, previous_identity
                )
            self.transcripts_table.selectRow(restored if restored >= 0 else 0)
            if restored >= 0:
                restore_vertical_scrollbar(self.transcripts_table, previous_scroll)
            self._show_selected_transcript()
        else:
            self.transcript_text.clear()

    def _transcript_row_for(self, role: int, wanted: str) -> int:
        """The first transcript row whose `role` data equals `wanted`, or -1.

        The empty-`wanted` early-out is equivalent to the scan today, because
        every column-0 item is given both roles and neither is ever empty --
        so mutation testing cannot distinguish it. It is kept so that a row
        later built without one of those roles cannot be matched by "nothing
        was selected".
        """
        if not wanted:
            return -1
        for row in range(self.transcripts_table.rowCount()):
            item = self.transcripts_table.item(row, 0)
            if item is not None and str(item.data(role) or "") == wanted:
                return row
        return -1

    def _show_selected_transcript(self) -> None:
        row = self.transcripts_table.currentRow()
        item = self.transcripts_table.item(row, 0) if row >= 0 else None
        if item is None:
            self.transcript_text.clear()
            return
        transcript = str(item.data(QtCore.Qt.UserRole) or "")
        label = str(item.data(QtCore.Qt.UserRole + 1) or "Transcript")
        if transcript:
            self.transcript_text.setPlainText(f"{label}\n\n{transcript}")
        else:
            # The Preview cell says why there is no text: none was produced
            # or stored, or the case failed (with its error).
            preview = self.transcripts_table.item(row, 5)
            reason = preview.text() if preview is not None else ""
            self.transcript_text.setPlainText(
                f"{label}\n\n{reason or _BENCHMARK_NO_TRANSCRIPT_TEXT}"
            )

    def _ticked_transcripts(self) -> dict[str, str]:
        """Each ticked row's key and transcript."""
        ticked: dict[str, str] = {}
        for row in range(self.transcripts_table.rowCount()):
            box = self.transcripts_table.check_item(row)
            if box is not None and box.checkState() == QtCore.Qt.Checked:
                model = self.transcripts_table.item(row, 0)
                ticked[str(model.data(QtCore.Qt.UserRole + 2))] = str(
                    model.data(QtCore.Qt.UserRole)
                )
        return ticked

    def _on_transcript_checks_changed(self) -> None:
        if self._building_transcript_rows:
            return
        ticked = self._ticked_transcripts()
        kept = dict.fromkeys(key for key in self._compare_order if key in ticked)
        # Existing ticks keep their place. One gesture adds its new rows in list order.
        self._compare_order = list(kept | ticked)
        self._update_transcript_comparison()

    def _ticked_for_comparison(self) -> tuple[list[ComparedTranscript], int]:
        """The ticked runs in tick order, and how many rows could be ticked."""
        rows: dict[str, QtWidgets.QTableWidgetItem] = {}
        for row in range(self.transcripts_table.rowCount()):
            if self.transcripts_table.check_item(row) is not None:
                item = self.transcripts_table.item(row, 0)
                rows[str(item.data(QtCore.Qt.UserRole + 2))] = item
        ticked = [
            ComparedTranscript(
                key=key,
                title=str(rows[key].data(QtCore.Qt.UserRole + 1)),
                figures=str(rows[key].data(_TRANSCRIPT_FIGURES_ROLE)),
                text=str(rows[key].data(QtCore.Qt.UserRole)),
            )
            for key in self._compare_order
        ]
        return ticked, len(rows)

    def _update_transcript_comparison(self) -> None:
        ticked, markable = self._ticked_for_comparison()
        self._fit_compare_button(markable)
        count = len(ticked)
        master = self.transcripts_table.header_check
        master.setEnabled(markable > 0)
        master.setCheckState(
            QtCore.Qt.Unchecked
            if not count
            else QtCore.Qt.Checked
            if count == markable
            else QtCore.Qt.PartiallyChecked
        )
        self.compare_button.setText(compare_button_text(count))
        self.compare_button.setEnabled(count >= 2)
        if count >= 2:
            hint = COMPARE_READY_HINT
        else:
            hint = COMPARE_HINT if markable >= 2 else COMPARE_NEEDS_TWO_HINT
        self.compare_button.setToolTip(hint)
        self.compare_hint.setText("" if count >= 2 else hint)
        # Only a shown window follows the ticks (a minimised one is shown); a
        # closed one is brought up to date when it opens again. Comparing for
        # a closed window took 0.5 to 1.2 s per tick with 5,000-word texts.
        if self.compare_window is not None and self.compare_window.isVisible():
            self.compare_window.pane.set_transcripts(ticked, markable)

    def _fit_compare_button(self, markable: int) -> None:
        """Size the button for its widest label, so a tick never resizes it."""
        self._compare_markable = markable
        digits = len(str(max(markable, 99)))
        if digits <= self._compare_button_digits:
            return
        self._compare_button_digits = digits
        reserve_button_width_for_texts(
            self.compare_button, (compare_button_text(int("8" * digits)),)
        )

    def add_compare_controls(self, row: QtWidgets.QHBoxLayout) -> None:
        """Put Compare and its hint into ``row``; the hint takes the spare
        width, so the row needs no stretch of its own."""
        row.addWidget(self.compare_button)
        row.addWidget(self.compare_hint, 1)
        self.compare_button.show()
        self.compare_hint.show()

    def open_transcript_comparison(self) -> None:
        """Show the ticked runs side by side; raise the window if it is open."""
        owner = self.window()
        if self.compare_window is None:
            self.compare_window = TranscriptCompareWindow(self)
        if owner is not self._compare_owner:
            if self._compare_owner is not None:
                self._compare_owner.removeEventFilter(self)
            owner.installEventFilter(self)
            self._compare_owner = owner
        self.compare_window.set_run_title(self._run_title)
        self.compare_window.pane.set_transcripts(*self._ticked_for_comparison())
        self.compare_window.show_or_restore()
        self.compare_window.raise_()
        self.compare_window.activateWindow()

    def close_transcript_comparison(self) -> None:
        if self.compare_window is not None:
            self.compare_window.close()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.compare_button and event.type() in (
            QtCore.QEvent.Polish,
            QtCore.QEvent.StyleChange,
            QtCore.QEvent.FontChange,
        ):
            self._compare_button_digits = 0
            self._fit_compare_button(self._compare_markable)
        # The owning window closed or was hidden by the program (a dialog's
        # Close hides it); minimising is a spontaneous hide and keeps it.
        if watched is self._compare_owner and (
            event.type() == QtCore.QEvent.Close
            or (event.type() == QtCore.QEvent.Hide and not event.spontaneous())
        ):
            self.close_transcript_comparison()
        return super().eventFilter(watched, event)

    def _show_run(self, identity: str | None, title: str) -> None:
        """Note which run the rows show; another run closes the comparison.

        A live run's finish loads its stored entry: the same run, so the
        window stays (its ticks survive the rebuild too).
        """
        same_run = identity == self._run_identity or (
            self._run_identity == _LIVE_RUN and identity not in (None, _LIVE_RUN)
        )
        if not same_run:
            self.close_transcript_comparison()
            self.transcripts_table.check_anchor = None
        self._run_identity = identity
        self._run_title = title
        if self.compare_window is not None:
            self.compare_window.set_run_title(title)


class BenchmarkResultsColumnLayout(QtCore.QObject):
    """The results columns' widths and order as the user last arranged them.

    One instance per settings dialog, shared by the tab's panel and every
    results window it opens, as a template: a view copies it once, when it is
    built, and updates the template when a column is moved or resized.
    So the next window starts like the view arranged last, and no view that
    is already open changes because another was arranged (a width dragged in
    one window reached the others at their next redraw, a sort click or a
    live case). The shared timer keeps writes off the mouse-move path.
    """

    def __init__(self) -> None:
        super().__init__()
        self._store = BenchmarkUIStateStore()
        self.widths, self.order = self._store.columns(_BENCHMARK_RESULT_COLUMNS)
        self._save_pending = False
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self._save)
        QtWidgets.QApplication.instance().aboutToQuit.connect(self.flush)

    def update(self, widths: dict[int, int], order: list[int]) -> None:
        self.widths = widths.copy()
        self.order = order.copy()
        self._save_pending = True
        self._save_timer.start()

    def flush(self) -> None:
        # Qt can destroy the timer before a results panel's last hide event.
        if shiboken6.isValid(self._save_timer):
            self._save_timer.stop()
        if self._save_pending:
            self._save()

    def _save(self) -> None:
        if self.widths or self.order:
            saved = self._store.save_columns(
                _BENCHMARK_RESULT_COLUMNS, self.widths, self.order
            )
        else:
            saved = self._store.clear_columns()
        self._save_pending = not saved

    def reset(self) -> None:
        self.widths.clear()
        self.order.clear()
        self._save_pending = True
        self.flush()


class BenchmarkResultsPanel(QtWidgets.QWidget):
    """The Results view: the sortable case table over the details tabs.

    The Benchmark tab embeds one instance and keeps its old widget attribute
    names as aliases to this panel's widgets; ``BenchmarkResultsWindow`` puts
    another instance in a top-level window so two stored runs can be read side
    by side. Everything that fills the table lives here and nowhere else, so
    the tab and a pop-out cannot drift apart.
    """

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        *,
        column_layout: BenchmarkResultsColumnLayout | None = None,
    ) -> None:
        super().__init__(parent)
        # The cases currently shown, always in run order; the sort state only
        # decides how they are laid out, so it survives a live run appending a
        # case and a history entry being loaded.
        self._benchmark_results_cases: list[BenchmarkCase] = []
        self._benchmark_results_sort: tuple[int, QtCore.Qt.SortOrder] | None = None
        self._column_layout = column_layout or BenchmarkResultsColumnLayout()
        # This view's own arrangement, from the template as it is now.
        self._column_widths = dict(self._column_layout.widths)
        self._column_order = list(self._column_layout.order)
        # True while the panel itself sizes or moves columns, so only what the
        # user does is remembered as their arrangement.
        self._arranging_columns = False
        # The model names a running benchmark will show (`begin_run`): the
        # Model column is sized for them from the start, so a case arriving
        # mid-run never widens it and moves the columns right of it.
        self._reserved_model_names: list[str] = []

        # Expanding, because the group box that hosts the panel in the tab
        # gives its extra height to whichever child asks for it -- the splitter
        # did before the panel wrapped it, and a Preferred wrapper would have
        # kept the results area at its minimum.
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self._splitter.setChildrenCollapsible(False)

        self._results_table = QtWidgets.QTableWidget(0, len(_BENCHMARK_RESULT_COLUMNS))
        self._results_table.setTabKeyNavigation(False)
        self._results_table.setHorizontalHeaderLabels(list(_BENCHMARK_RESULT_COLUMNS))
        for column in range(len(_BENCHMARK_RESULT_COLUMNS)):
            header_item = self._results_table.horizontalHeaderItem(column)
            if header_item is None:
                continue
            explanation = _BENCHMARK_TIME_TOOLTIPS.get(header_item.text())
            if column == _BENCHMARK_RESULT_DEVICE_COLUMN:
                explanation = _BENCHMARK_DEVICE_COLUMN_TOOLTIP
            tooltip = _BENCHMARK_SORT_TOOLTIP
            if explanation:
                tooltip = f"{explanation}\n\n{tooltip}"
            header_item.setToolTip(tooltip)
        self._results_table.setStyleSheet(_BENCHMARK_RESULT_SURFACE_STYLESHEET)
        self._results_table.verticalHeader().setVisible(False)
        row_height = compact_table_row_height(self._results_table)
        self._results_table.verticalHeader().setMinimumSectionSize(row_height)
        self._results_table.verticalHeader().setDefaultSectionSize(row_height)
        # The header and two rows; more only when the tab has the height. The
        # minimums of this panel and of the History box decide how short a
        # dialog can show the whole tab, and 110 px here, 220 px for the
        # details and 210/400 px for the two boxes needed an 806 px dialog:
        # on the 680 px one a 1366x768 screen allows, the Results action row
        # lay below the visible page.
        self._results_table.setMinimumHeight(
            self._results_table.horizontalHeader().sizeHint().height()
            + 2 * row_height
            + 2 * self._results_table.frameWidth()
        )
        self._results_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self._results_table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self._results_table.setHorizontalScrollMode(
            QtWidgets.QAbstractItemView.ScrollPerPixel
        )
        self._results_table.setVerticalScrollMode(
            QtWidgets.QAbstractItemView.ScrollPerPixel
        )
        results_header = self._results_table.horizontalHeader()
        # Every column is as wide as its content and the user may drag or move
        # it; nothing stretches, so the spare width of a wide window lies after
        # the last column. With Model stretching, a maximised window put the
        # model names at the far left and their figures at the far right.
        # `_fit_result_columns` sizes the columns the user has not resized.
        # "Device", not "Resolved Device" (its tooltip says resolved): the
        # long caption alone took 54 px.
        results_header.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        results_header.setStretchLastSection(False)
        results_header.setSectionsMovable(True)
        results_header.sectionResized.connect(self._remember_column_width)
        results_header.sectionMoved.connect(self._remember_column_order)
        results_header.setSectionsClickable(True)
        # Switched on once and left on: every header's content width includes
        # the arrow's space only while the flag is on (measured on the `#`
        # column: 56 against 32 px), so with the flag off the arrow would not
        # fit a content-sized column. The "no sort" state uses section -1
        # instead, which paints no arrow at all.
        results_header.setSortIndicatorShown(True)
        results_header.sectionClicked.connect(self._on_header_clicked)
        self._column_menu = QtWidgets.QMenu(results_header)
        self._column_menu.addAction("Reset columns", self._reset_columns)
        results_header.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        results_header.customContextMenuRequested.connect(self._open_column_menu)
        column_menu_shortcut = QtGui.QShortcut(
            QtGui.QKeySequence("Shift+F10"), self._results_table
        )
        column_menu_shortcut.setContext(QtCore.Qt.WidgetShortcut)
        column_menu_shortcut.activated.connect(
            lambda: self._open_column_menu(QtCore.QPoint(0, results_header.height()))
        )
        self._apply_sort_indicator()
        _keep_vertical_scrollbar_beside_rows(self._results_table)
        self._apply_column_order()
        self._fit_result_columns(grow_only=False)
        self._splitter.addWidget(self._results_table)

        self._details_view = _BenchmarkDetailsView()
        # The tab bar and two overview rows (see the results table).
        self._details_view.setMinimumHeight(_BENCHMARK_DETAILS_MINIMUM_HEIGHT_PX)
        self._splitter.addWidget(self._details_view)
        self._splitter.setSizes([130, 260])
        layout.addWidget(self._splitter)

    @property
    def results_table(self) -> QtWidgets.QTableWidget:
        return self._results_table

    @property
    def details_view(self) -> _BenchmarkDetailsView:
        return self._details_view

    @property
    def splitter(self) -> QtWidgets.QSplitter:
        return self._splitter

    def show_entry(self, entry: BenchmarkHistoryEntry) -> None:
        """Show a stored run: its cases plus its full context and transcripts."""
        self._benchmark_results_cases = list(entry.cases)
        self._reserved_model_names = []
        # Another run: its own content decides the widths, not the last one's.
        self._render(grow_only=False)
        self._details_view.set_entry(entry)

    def begin_run(self, summary: str, model_names: list[str]) -> None:
        """Empty the table for a run that will measure *model_names*.

        The columns are fitted afresh, with the Model column already as wide
        as the longest of those names: the other columns size to headers
        wider than any value, so no finishing case moves a column.
        """
        self._benchmark_results_cases = []
        self._reserved_model_names = list(dict.fromkeys(model_names))
        self._render(grow_only=False)
        self._details_view.set_live_results(summary, [])

    def show_live(self, summary: str, cases: list[BenchmarkCase]) -> None:
        """Show the cases a running benchmark has finished so far."""
        self.show_cases(cases)
        self._details_view.set_live_results(summary, cases)

    def show_cases(self, cases: list[BenchmarkCase]) -> None:
        """Fill the table only, keeping whatever sort the reader chose.

        Columns only widen here: a case finishing mid-run must not narrow a
        column and move the ones right of it while the reader looks at them.
        """
        self._benchmark_results_cases = list(cases)
        self._render(grow_only=True)

    def clear(self) -> None:
        self._benchmark_results_cases = []
        self._reserved_model_names = []
        self._render(grow_only=False)
        self._details_view.clear()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        # Measured again once polished: the header's padding comes from the
        # stylesheet, and widths taken before the first show came out short.
        super().showEvent(event)
        self._fit_result_columns(grow_only=True)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        if not event.spontaneous():
            self._column_layout.flush()
        super().hideEvent(event)

    def _fit_result_columns(self, *, grow_only: bool) -> None:
        """Size each column the user has not resized to its content.

        The content is the wider of the header (sort arrow included) and the
        widest cell; for the Model column also the names a running benchmark
        reserved. A column the user dragged keeps the width they gave it.
        """
        table = self._results_table
        header = table.horizontalHeader()
        self._arranging_columns = True
        try:
            for column in range(table.columnCount()):
                width = self._column_widths.get(column)
                if width is None:
                    width = max(
                        header.sectionSizeFromContents(column).width(),
                        table.sizeHintForColumn(column),
                    )
                    if column == _BENCHMARK_RESULT_MODEL_COLUMN:
                        width = max(width, self._reserved_model_names_width())
                    if grow_only:
                        width = max(width, header.sectionSize(column))
                header.resizeSection(column, width)
        finally:
            self._arranging_columns = False

    def _reserved_model_names_width(self) -> int:
        """The Model cells the reserved names will need, measured as cells.

        A hidden one-column table with the same stylesheet and font holds the
        names, so the cell padding is the style's own, not a guessed constant.
        """
        names = self._reserved_model_names
        if not names:
            return 0
        # Parentless and Python-owned: destroyed when this returns.
        probe = QtWidgets.QTableWidget(len(names), 1)
        probe.setStyleSheet(self._results_table.styleSheet())
        probe.setFont(self._results_table.font())
        for row, name in enumerate(names):
            probe.setItem(row, 0, QtWidgets.QTableWidgetItem(name))
        probe.ensurePolished()
        return probe.sizeHintForColumn(0)

    def _apply_column_order(self) -> None:
        header = self._results_table.horizontalHeader()
        order = self._column_order or range(header.count())
        self._arranging_columns = True
        try:
            for visual, logical in enumerate(order):
                header.moveSection(header.visualIndex(logical), visual)
        finally:
            self._arranging_columns = False

    def _remember_column_width(self, column: int, _old: int, new: int) -> None:
        if not self._arranging_columns:
            self._column_widths[int(column)] = int(new)
            self._publish_column_arrangement()

    def _remember_column_order(self, *_args: int) -> None:
        if self._arranging_columns:
            return
        header = self._results_table.horizontalHeader()
        self._column_order = [
            header.logicalIndex(visual) for visual in range(header.count())
        ]
        self._publish_column_arrangement()

    def _publish_column_arrangement(self) -> None:
        """This view's arrangement becomes the one the next view starts from."""
        self._column_layout.update(self._column_widths, self._column_order)

    def _open_column_menu(self, pos: QtCore.QPoint) -> None:
        header = self._results_table.horizontalHeader()
        self._column_menu.popup(header.viewport().mapToGlobal(pos))

    def _reset_columns(self) -> None:
        self._column_widths.clear()
        self._column_order.clear()
        self._apply_column_order()
        self._fit_result_columns(grow_only=False)
        self._column_layout.reset()

    def set_status_text(self, text: str) -> None:
        """Show an interim line where a complete entry would go."""
        self._details_view.setPlainText(str(text))

    def show_without_results(self, status: str, result: str, summary: str) -> None:
        """An empty table and the run's status and outcome in the details."""
        self.show_cases([])
        self._details_view.show_without_results(status, result, summary)

    def _render(self, *, grow_only: bool = True) -> None:
        cases = self._benchmark_results_cases
        table = self._results_table
        table.setRowCount(len(cases))
        order = _benchmark_result_order(cases, self._benchmark_results_sort)
        for row, index in enumerate(order):
            case = cases[index]
            for column, value in enumerate(_benchmark_result_row_values(index, case)):
                item = QtWidgets.QTableWidgetItem(value)
                if column == _BENCHMARK_RESULT_STATUS_COLUMN:
                    # The cell stays "OK" (the column sizes to its header);
                    # an explicit choice that was not honoured is said here.
                    note = benchmark_request_note(case)
                    detail = "\n".join(
                        filter(
                            None,
                            (
                                note[:1].upper() + note[1:],
                                case.error or case.runtime_details,
                            ),
                        )
                    )
                    if detail:
                        item.setToolTip(detail)
                elif column == _BENCHMARK_RESULT_MODEL_COLUMN:
                    # Whole on hover where a column the user narrowed elides it.
                    item.setToolTip(value)
                table.setItem(row, column, item)
        self._fit_result_columns(grow_only=grow_only)

    def _on_header_clicked(self, column: int) -> None:
        self._benchmark_results_sort = _next_benchmark_sort_state(
            self._benchmark_results_sort,
            int(column),
        )
        self._apply_sort_indicator()
        self._render()

    def _apply_sort_indicator(self) -> None:
        header = self._results_table.horizontalHeader()
        if self._benchmark_results_sort is None:
            # Verified on PySide6 6.11.1: section -1 keeps
            # `isSortIndicatorShown()` True but paints no arrow on any column,
            # which is what the run-order state needs -- see the comment where
            # the flag is switched on.
            header.setSortIndicator(-1, QtCore.Qt.AscendingOrder)
            return
        column, order = self._benchmark_results_sort
        header.setSortIndicator(column, order)


def _benchmark_results_window_title(entry: BenchmarkHistoryEntry) -> str:
    options = entry.options
    audio = options.audio_name or Path(options.audio_path).name or "-"
    count = len(options.model_names)
    models = "1 model" if count == 1 else f"{count} models"
    created = _benchmark_created_label(entry.created_at)
    return f"Benchmark {created} · {audio} · {models}"


class BenchmarkResultsWindow(RememberedBenchmarkWindow):
    """One stored benchmark run, in a resizable window of its own.

    Several of these can be open at once, so runs can be read side by side on
    a large screen. It is a read-only view of a stored entry: a live run is
    shown in the Benchmark tab and never here, so opening one cannot disturb
    the case list the running benchmark appends to.
    """

    def __init__(
        self,
        entry: BenchmarkHistoryEntry,
        *,
        export_entry: Callable[[BenchmarkHistoryEntry], None],
        run_again: Callable[[BenchmarkHistoryEntry], None],
        available_size: QtCore.QSize | None = None,
        column_layout: BenchmarkResultsColumnLayout | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__("results_window", parent)
        self._entry = entry
        self._export_entry = export_entry
        self.setWindowTitle(_benchmark_results_window_title(entry))
        self.setWindowIcon(load_app_icon())
        self.setModal(False)
        self.setWindowFlag(QtCore.Qt.Window, True)
        self.setWindowFlag(QtCore.Qt.WindowSystemMenuHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMinimizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMaximizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowCloseButtonHint, True)
        target_size = QtCore.QSize(_BENCHMARK_RESULTS_WINDOW_DEFAULT_SIZE)
        screen = parent.screen() if parent is not None else self.screen()
        if screen is not None:
            target_size = target_size.boundedTo(screen.availableSize() * 0.85)
        if available_size is not None and available_size.isValid():
            target_size = target_size.boundedTo(available_size)
        self.resize(target_size)
        self.setMinimumSize(_BENCHMARK_RESULTS_WINDOW_MINIMUM_SIZE)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)
        self.panel = BenchmarkResultsPanel(column_layout=column_layout)
        self.panel.show_entry(entry)
        layout.addWidget(self.panel, 1)

        actions = QtWidgets.QHBoxLayout()
        configure_button_row(actions)
        self.export_button = QtWidgets.QPushButton("Export...")
        self.export_button.setToolTip(
            "Export this run to CSV, XLSX, or Markdown. It stays in Benchmark "
            "History either way."
        )
        self.export_button.clicked.connect(self._export)
        self.run_again_button = QtWidgets.QPushButton(_BENCHMARK_RUN_AGAIN_TEXT)
        self.run_again_button.setToolTip(_BENCHMARK_RUN_AGAIN_TOOLTIP)
        self.run_again_button.clicked.connect(lambda: run_again(self._entry))
        self.close_button = QtWidgets.QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        self.panel.details_view.add_compare_controls(actions)
        actions.addWidget(self.run_again_button)
        actions.addWidget(self.export_button)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        self.restore_remembered_size(available_size)

    @property
    def entry(self) -> BenchmarkHistoryEntry:
        return self._entry

    def _export(self) -> None:
        # The settings dialog owns the export flow (file dialog, format
        # inference, error reporting); it is passed in rather than duplicated.
        self._export_entry(self._entry)


def _facade():
    """Return the settings_dialog facade module.

    Imported lazily so this mixin module has no import-time dependency on the
    facade (which imports this module), and so the monkeypatched
    ``stt_app.settings_dialog.run_benchmark_cases`` still resolves at call time.
    """
    import stt_app.settings_dialog as facade

    return facade


class _BenchmarkMixin:
    def _build_benchmark_tab(self) -> None:
        """Build the Benchmark tab: history and results, viewed directly.

        Viewing results/history is the frequent action; running a benchmark
        is rare. So the tab shows the viewing parts (history + results)
        directly, filling the tab via a vertical splitter, with a compact
        header row to open the "Run Benchmark" window and to show live
        status while a run is in progress. The run side (model selection,
        run options, run/cancel controls) lives only in that pop-out window,
        built by ``_build_benchmark_window``.
        """
        # A scroll area like every other tab, so a dialog shorter than the
        # page's minimum height scrolls instead of clipping the action row
        # (the splitter squeezes the tables down to their minimums first). No
        # horizontal bar: the dialog's minimum width already covers the page.
        scroll, tab = self._create_scroll_tab()
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        header_row = QtWidgets.QHBoxLayout()
        self._configure_button_row(header_row)
        self.open_benchmark_window_button = QtWidgets.QPushButton(
            _BENCHMARK_RUN_BUTTON_IDLE_TEXT
        )
        self.open_benchmark_window_button.clicked.connect(self._open_benchmark_window)
        header_row.addWidget(self.open_benchmark_window_button)
        header_button_height = self.open_benchmark_window_button.sizeHint().height()
        self.benchmark_status_label = ElidingLabel("")
        make_label_selectable(self.benchmark_status_label)
        self.benchmark_status_label.setFixedHeight(header_button_height)
        header_row.addWidget(self.benchmark_status_label, 1)

        self.benchmark_progress_bar = QtWidgets.QProgressBar()
        self.benchmark_progress_bar.setFixedWidth(_BENCHMARK_PROGRESS_BAR_WIDTH_PX)
        self.benchmark_progress_bar.setFixedHeight(header_button_height)
        self.benchmark_progress_bar.setTextVisible(True)
        self.benchmark_progress_bar.setFormat("%v / %m cases")
        self.benchmark_progress_bar.setToolTip(
            "Cases finished. Click Show Progress... for the case list."
        )
        # The bar only exists while a run does, and the status label beside it
        # must not widen and re-elide when it appears and disappears.
        progress_policy = self.benchmark_progress_bar.sizePolicy()
        progress_policy.setRetainSizeWhenHidden(True)
        self.benchmark_progress_bar.setSizePolicy(progress_policy)
        self.benchmark_progress_bar.hide()
        header_row.addWidget(self.benchmark_progress_bar)
        layout.addLayout(header_row)

        self.benchmark_main_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.benchmark_main_splitter.setChildrenCollapsible(False)

        history_box = self._build_benchmark_history_box()
        results_box = self._build_benchmark_results_box()

        self.benchmark_main_splitter.addWidget(history_box)
        self.benchmark_main_splitter.addWidget(results_box)
        self.benchmark_main_splitter.setSizes([220, 420])
        layout.addWidget(self.benchmark_main_splitter, 1)
        layout.addLayout(self._build_benchmark_action_row())

        self._benchmark_tab_index = self.tabs.addTab(scroll, "Benchmark")
        # True while Results shows a finished run whose history write failed:
        # Results then holds its only copy, and a selection asks first.
        self._benchmark_shown_entry_unsaved = False
        self._build_benchmark_window()

    def _build_benchmark_action_row(self) -> QtWidgets.QHBoxLayout:
        """The one action row under History and Results.

        On the left what acts on the run Results shows, on the right what acts
        on History itself. It sits under the splitter, not inside either box,
        so dragging the splitter never moves it and the two boxes need no row
        of their own (before, each had one, and "Open in Window" was in both).
        """
        actions = QtWidgets.QHBoxLayout()
        self._configure_button_row(actions)
        self.open_benchmark_results_window_button = QtWidgets.QPushButton(
            "Open in Window"
        )
        self.open_benchmark_results_window_button.setEnabled(False)
        self.open_benchmark_results_window_button.setToolTip(
            "Open the run shown in Results in its own window, so several runs "
            "can be compared side by side. While a benchmark runs, this opens "
            "the selected History row instead."
        )
        self.open_benchmark_results_window_button.clicked.connect(
            self._open_benchmark_subject_window
        )
        self.export_benchmark_results_button = QtWidgets.QPushButton("Export...")
        self.export_benchmark_results_button.setEnabled(False)
        self.export_benchmark_results_button.setToolTip(
            "Export the run shown in Results to CSV, XLSX or Markdown. Runs "
            "are already saved in Benchmark History."
        )
        self.export_benchmark_results_button.clicked.connect(
            self._export_benchmark_subject
        )
        self.run_benchmark_again_button = QtWidgets.QPushButton(
            _BENCHMARK_RUN_AGAIN_TEXT
        )
        self.run_benchmark_again_button.setEnabled(False)
        self.run_benchmark_again_button.setToolTip(_BENCHMARK_RUN_AGAIN_TOOLTIP)
        self.run_benchmark_again_button.clicked.connect(
            self._run_benchmark_subject_again
        )
        self.clear_benchmark_results_button = QtWidgets.QPushButton("Clear Loaded")
        self.clear_benchmark_results_button.setToolTip(
            "Clear the displayed result without deleting its saved history entry."
        )
        self.clear_benchmark_results_button.clicked.connect(
            self._clear_loaded_benchmark_result
        )
        self.delete_benchmark_history_button = QtWidgets.QPushButton("Delete Selected")
        self.delete_benchmark_history_button.setEnabled(False)
        self.delete_benchmark_history_button.clicked.connect(
            self._delete_selected_benchmark_history
        )
        self.clear_benchmark_history_button = QtWidgets.QPushButton("Clear History")
        self.clear_benchmark_history_button.clicked.connect(
            self._clear_benchmark_history
        )
        actions.addWidget(self.open_benchmark_results_window_button)
        actions.addWidget(self.export_benchmark_results_button)
        actions.addWidget(self.run_benchmark_again_button)
        actions.addWidget(self.clear_benchmark_results_button)
        self.benchmark_results_panel.details_view.add_compare_controls(actions)
        actions.addWidget(self.delete_benchmark_history_button)
        actions.addWidget(self.clear_benchmark_history_button)
        return actions

    def _build_benchmark_history_box(self) -> QtWidgets.QGroupBox:
        history_box = QtWidgets.QGroupBox("Benchmark History")
        history_layout = QtWidgets.QVBoxLayout(history_box)
        history_layout.setContentsMargins(10, 10, 10, 10)
        history_layout.setSpacing(6)

        self.benchmark_history_note_label = QtWidgets.QLabel(
            "Runs that produce results are saved here automatically, including "
            "partial canceled runs. Export creates a separate file for sharing "
            "or analysis."
        )
        self.benchmark_history_note_label.setWordWrap(True)
        self._style_note_label(self.benchmark_history_note_label)
        history_layout.addWidget(self.benchmark_history_note_label)

        self.benchmark_history_list = _BenchmarkHistoryTable(
            0, len(_BENCHMARK_HISTORY_COLUMNS)
        )
        self.benchmark_history_list.setHorizontalHeaderLabels(
            list(_BENCHMARK_HISTORY_COLUMNS)
        )
        best_rtf = self.benchmark_history_list.horizontalHeaderItem(
            _BENCHMARK_HISTORY_BEST_RTF_COLUMN
        )
        best_rtf.setToolTip(
            f"Lowest average RTF among the measured cases. {_BENCHMARK_RTF_TOOLTIP}"
        )
        self.benchmark_history_list.setMinimumHeight(90)
        # Tab leaves the table: with cell-by-cell navigation a keyboard user
        # who had selected a row with the arrows could not reach the five
        # buttons that selection enables (26 Tab presses, all inside).
        self.benchmark_history_list.setTabKeyNavigation(False)
        self.benchmark_history_list.setEditTriggers(
            QtWidgets.QAbstractItemView.NoEditTriggers
        )
        self.benchmark_history_list.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectRows
        )
        self.benchmark_history_list.setSelectionMode(
            QtWidgets.QAbstractItemView.SingleSelection
        )
        self.benchmark_history_list.setAlternatingRowColors(True)
        # Same surface as the Results table so the tab reads as one design.
        self.benchmark_history_list.setStyleSheet(_BENCHMARK_RESULT_SURFACE_STYLESHEET)
        self.benchmark_history_list.verticalHeader().setVisible(False)
        # The rows of the other two tables of this tab (the style's own 30 px
        # made six runs overflow a default-size dialog by a row).
        row_height = compact_table_row_height(self.benchmark_history_list)
        self.benchmark_history_list.verticalHeader().setMinimumSectionSize(row_height)
        self.benchmark_history_list.verticalHeader().setDefaultSectionSize(row_height)
        self.benchmark_history_list.setHorizontalScrollMode(
            QtWidgets.QAbstractItemView.ScrollPerPixel
        )
        self.benchmark_history_list.setVerticalScrollMode(
            QtWidgets.QAbstractItemView.ScrollPerPixel
        )
        # No scroll bar policy on purpose: Qt's default, as needed, shows the
        # vertical bar only while the rows overflow. It was AlwaysOn so that its
        # arrival could not narrow a column, which left a disabled bar beside a
        # list that fits; Models is last and the one stretching column, so the
        # bar's arrival now moves nothing but the end of that column.
        # Widths come from `_pin_benchmark_history_columns`, which needs the
        # polished table.
        history_header = self.benchmark_history_list.horizontalHeader()
        history_header.setSectionResizeMode(
            _BENCHMARK_HISTORY_MODELS_COLUMN, QtWidgets.QHeaderView.Stretch
        )
        self.benchmark_history_list.itemSelectionChanged.connect(
            self._on_benchmark_history_selection_changed
        )
        # A double-click or Enter opens the run in its own window, as Open in
        # Window does; the click before it has already shown it on the tab.
        self.benchmark_history_list.itemActivated.connect(
            self._open_benchmark_history_item_window
        )
        history_layout.addWidget(self.benchmark_history_list, 1)

        return history_box

    def _build_benchmark_results_box(self) -> QtWidgets.QGroupBox:
        results_box = QtWidgets.QGroupBox("Results")
        results_box.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )
        results_layout = QtWidgets.QVBoxLayout(results_box)
        results_layout.setContentsMargins(10, 10, 10, 10)
        results_layout.setSpacing(6)
        # One column arrangement for this panel and every results window.
        self._benchmark_results_column_layout = BenchmarkResultsColumnLayout()
        self.benchmark_results_panel = BenchmarkResultsPanel(
            column_layout=self._benchmark_results_column_layout
        )
        # Aliases, not copies: every seam that addressed these widgets before
        # the panel existed -- the rest of this mixin and the tests -- keeps
        # working, and there is still exactly one of each widget.
        self.benchmark_results_splitter = self.benchmark_results_panel.splitter
        self.benchmark_results_table = self.benchmark_results_panel.results_table
        self.benchmark_summary_text = self.benchmark_results_panel.details_view
        self.benchmark_transcripts_table = self.benchmark_summary_text.transcripts_table
        self.benchmark_transcript_text = self.benchmark_summary_text.transcript_text
        results_layout.addWidget(self.benchmark_results_panel)

        return results_box

    def _build_benchmark_window(self) -> None:
        """Build the resizable pop-out window that hosts the "run" UI.

        Owned by the settings dialog (parent=self) so it hides/closes together
        with it; re-opening the "Run Benchmark..." button raises the existing
        window instead of creating a second one (see
        ``_open_benchmark_window``). Only the model selection, audio picker,
        run options, and run/cancel controls live here; history and results
        stay in the Benchmark tab so they remain visible while a benchmark
        runs.
        """
        window = RememberedBenchmarkWindow("run_window", self)
        self.benchmark_window = window
        window.setWindowTitle("Run Benchmark")
        window.setWindowIcon(load_app_icon())
        window.setModal(False)
        window.setWindowFlag(QtCore.Qt.Window, True)
        window.setWindowFlag(QtCore.Qt.WindowSystemMenuHint, True)
        window.setWindowFlag(QtCore.Qt.WindowMinimizeButtonHint, True)
        window.setWindowFlag(QtCore.Qt.WindowMaximizeButtonHint, True)
        window.setWindowFlag(QtCore.Qt.WindowCloseButtonHint, True)
        # Tall enough that expanding "Show Run Options" leaves the installed-
        # models list usable without manual resizing, bounded to the available
        # screen so the default never exceeds small displays.
        target_size = QtCore.QSize(_BENCHMARK_WINDOW_DEFAULT_SIZE)
        available_size = self._available_dialog_size()
        if available_size.isValid():
            target_size = target_size.boundedTo(available_size)
        window.resize(target_size)
        window.setMinimumSize(_BENCHMARK_WINDOW_MINIMUM_SIZE)
        # The first open makes room for the default case rows, and fills in
        # the options of the newest stored run (`_open_benchmark_window`).
        self._benchmark_window_fitted = False
        self._benchmark_window_prefilled = False

        outer_layout = QtWidgets.QVBoxLayout(window)
        outer_layout.setContentsMargins(10, 10, 10, 10)
        outer_layout.setSpacing(6)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.benchmark_setup_scroll = scroll

        setup_box = QtWidgets.QWidget()
        self.benchmark_setup_box = setup_box
        scroll.setWidget(setup_box)
        setup_layout = QtWidgets.QVBoxLayout(setup_box)
        setup_layout.setContentsMargins(10, 10, 10, 10)
        setup_layout.setSpacing(6)

        intro = QtWidgets.QLabel(
            "Benchmark installed local models against one audio file. "
            "Results appear live on the Benchmark tab and are saved to history "
            "automatically. Test Auto, GPU-only, CPU-only, DirectML, or WebGPU "
            "targets on this machine."
        )
        intro.setWordWrap(True)
        self._style_note_label(intro)
        setup_layout.addWidget(intro)

        audio_box = QtWidgets.QGroupBox("Audio Sample")
        audio_layout = QtWidgets.QVBoxLayout(audio_box)
        audio_row = QtWidgets.QHBoxLayout()
        self._configure_button_row(
            audio_row,
            spacing=_INLINE_FIELD_BUTTON_SPACING_PX,
        )
        self.benchmark_audio_edit = QtWidgets.QLineEdit()
        self.benchmark_audio_edit.setPlaceholderText(
            "Choose an audio file or use the last recording"
        )
        self.benchmark_audio_edit.textChanged.connect(
            lambda _text: self._update_benchmark_audio_status()
        )
        self.benchmark_audio_browse_button = QtWidgets.QPushButton("Choose file...")
        self.benchmark_audio_browse_button.clicked.connect(
            self._choose_benchmark_audio_file
        )
        self.benchmark_audio_last_button = QtWidgets.QPushButton("Use last recording")
        self.benchmark_audio_last_button.clicked.connect(
            self._use_last_recording_for_benchmark
        )
        self._match_field_button_height(
            self.benchmark_audio_edit,
            self.benchmark_audio_browse_button,
            self.benchmark_audio_last_button,
        )
        audio_row.addWidget(self.benchmark_audio_edit, 1)
        audio_row.addWidget(self.benchmark_audio_browse_button)
        audio_row.addWidget(self.benchmark_audio_last_button)
        audio_layout.addLayout(audio_row)

        self.benchmark_audio_status_label = QtWidgets.QLabel(
            "No audio sample selected."
        )
        make_label_selectable(self.benchmark_audio_status_label)
        self.benchmark_audio_status_label.setWordWrap(True)
        self._style_note_label(self.benchmark_audio_status_label)
        # Two lines reserved: a long path wrapped to a second line and moved
        # the model list, the case list and everything under them by 9 px.
        self._reserve_dynamic_hint_height(self.benchmark_audio_status_label)
        # And one pixel of minimum width, for the reason
        # `_let_wrapped_labels_narrow` gives (it covers the tab pages, not this
        # window): a wrapped label's minimum is its longest word, so a
        # 180-character file name widened the content to 1464 px and put a
        # horizontal scroll bar under it.
        self.benchmark_audio_status_label.setMinimumWidth(1)
        audio_layout.addWidget(self.benchmark_audio_status_label)
        audio_help = QtWidgets.QLabel(
            "Use a representative sample. The benchmark measures model speed "
            "and runtime factor on this file."
        )
        audio_help.setWordWrap(True)
        self._style_note_label(audio_help)
        audio_layout.addWidget(audio_help)
        setup_layout.addWidget(audio_box)

        models_box = QtWidgets.QGroupBox("Installed Models")
        models_box.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Preferred,
        )
        models_layout = QtWidgets.QVBoxLayout(models_box)
        self.benchmark_models_list = _RowToggleListWidget()
        # Checkboxes rather than a selection: a plain click on one row of the
        # old ExtendedSelection list dropped every other choice, and nothing
        # on screen said that a highlighted row meant "will be measured". No
        # selection at all, so a highlight cannot read as a second state.
        self.benchmark_models_list.setSelectionMode(
            QtWidgets.QAbstractItemView.NoSelection
        )
        self._configure_compact_list_widget(
            self.benchmark_models_list,
            expand=True,
            adjust_to_contents=True,
        )
        self.benchmark_models_list.itemChanged.connect(
            lambda _item: self._update_benchmark_actions()
        )
        models_layout.addWidget(self.benchmark_models_list, 1)

        # Quality-of-life: bulk select/clear/refresh in one compact row, so
        # the user does not have to click each model individually (all
        # models are selected by default) and this area does not sprawl into
        # multiple oversized button rows.
        select_buttons_row = QtWidgets.QHBoxLayout()
        self._configure_button_row(select_buttons_row)
        self.benchmark_select_all_button = QtWidgets.QPushButton("Select all")
        self.benchmark_select_all_button.clicked.connect(
            lambda: self._set_all_benchmark_models_checked(True)
        )
        self.benchmark_deselect_all_button = QtWidgets.QPushButton("Deselect all")
        self.benchmark_deselect_all_button.clicked.connect(
            lambda: self._set_all_benchmark_models_checked(False)
        )
        self.refresh_benchmark_models_button = QtWidgets.QPushButton("Refresh")
        self.refresh_benchmark_models_button.clicked.connect(
            self._refresh_local_model_views
        )
        for button in (
            self.benchmark_select_all_button,
            self.benchmark_deselect_all_button,
            self.refresh_benchmark_models_button,
        ):
            button.setFixedWidth(_BENCHMARK_COMPACT_BUTTON_WIDTH_PX)
        self._match_field_button_height(
            self.benchmark_select_all_button,
            self.benchmark_deselect_all_button,
            self.refresh_benchmark_models_button,
        )
        select_buttons_row.addWidget(self.benchmark_select_all_button)
        select_buttons_row.addWidget(self.benchmark_deselect_all_button)
        select_buttons_row.addWidget(self.refresh_benchmark_models_button)
        select_buttons_row.addStretch(1)
        models_layout.addLayout(select_buttons_row)
        models_help = QtWidgets.QLabel(
            "Only locally available models can be benchmarked here. Download missing models on the Models tab first."
        )
        models_help.setWordWrap(True)
        self._style_note_label(models_help)
        models_layout.addWidget(models_help)
        setup_layout.addWidget(models_box)

        self.benchmark_options_toggle = QtWidgets.QToolButton()
        self.benchmark_options_toggle.setCheckable(True)
        self.benchmark_options_toggle.setChecked(False)
        # Use a small text triangle instead of the style-drawn QToolButton arrow,
        # which some styles render oversized and misaligned next to the label.
        self.benchmark_options_toggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
        self.benchmark_options_toggle.setArrowType(QtCore.Qt.NoArrow)
        self.benchmark_options_toggle.toggled.connect(
            self._set_benchmark_options_visible
        )
        setup_layout.addWidget(
            self.benchmark_options_toggle,
            0,
            QtCore.Qt.AlignLeft,
        )

        self.benchmark_options_box = QtWidgets.QGroupBox("Run Options")
        options_form = QtWidgets.QFormLayout(self.benchmark_options_box)
        options_form.setContentsMargins(10, 10, 10, 10)
        options_form.setHorizontalSpacing(10)
        options_form.setVerticalSpacing(6)

        self.benchmark_compute_type_combo = _WheelPassthroughComboBox()
        for value in ("int8", "float16", "float32"):
            self.benchmark_compute_type_combo.addItem(value, value)
        self.benchmark_compute_type_combo.setToolTip(
            "int8 is usually fastest and smallest. float16 is useful on capable GPUs. float32 is the most compatible but slowest."
        )
        compute_type_note = QtWidgets.QLabel()
        compute_type_note.setWordWrap(True)
        self._style_note_label(compute_type_note)
        options_form.addRow(
            "Compute Type",
            self._field_with_hint(self.benchmark_compute_type_combo, compute_type_note),
        )

        self.benchmark_webgpu_device_combo = _WheelPassthroughComboBox()
        webgpu_device_choices = (
            ("Auto (WebGPU -> DirectML -> CPU)", "auto"),
            ("GPU only (WebGPU -> DirectML)", "gpu"),
            ("CPU only", "cpu"),
            (BENCHMARK_GPU_CPU_COMPARISON_LABEL, "gpu,cpu"),
            ("DirectML only", "dml"),
            ("WebGPU only", "webgpu"),
            ("All explicit targets", "all"),
        )
        for label, value in webgpu_device_choices:
            if value in LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS:
                self.benchmark_webgpu_device_combo.addItem(label, value)
        self.benchmark_webgpu_device_combo.setToolTip(
            "Applies to the local ONNX models that can use a GPU: Cohere, Granite "
            "5.0 2B and Nemotron. Auto tries GPU first and falls back to CPU; "
            "GPU-only fails instead of using CPU. Nemotron has no WebGPU "
            "provider, so every GPU target means DirectML for it and duplicate "
            "targets are measured once."
        )
        webgpu_device_note = QtWidgets.QLabel()
        webgpu_device_note.setWordWrap(True)
        self._style_note_label(webgpu_device_note)
        options_form.addRow(
            "ONNX Device",
            self._field_with_hint(
                self.benchmark_webgpu_device_combo,
                webgpu_device_note,
            ),
        )

        self.benchmark_runs_spin = _WheelPassthroughSpinBox()
        self.benchmark_runs_spin.setRange(1, 10)
        self.benchmark_runs_spin.setValue(1)
        self.benchmark_runs_spin.setToolTip(
            "Run the same benchmark multiple times. More runs reduce noise but take longer."
        )
        runs_note = QtWidgets.QLabel(
            "Repeat count for the same audio sample. Higher values give more stable averages."
        )
        runs_note.setWordWrap(True)
        self._style_note_label(runs_note)
        options_form.addRow(
            "Runs",
            self._field_with_hint(self.benchmark_runs_spin, runs_note),
        )

        self.benchmark_beam_size_spin = _WheelPassthroughSpinBox()
        self.benchmark_beam_size_spin.setRange(1, 10)
        self.benchmark_beam_size_spin.setValue(5)
        self.benchmark_beam_size_spin.setToolTip(
            "Beam size controls decoding breadth. Higher values can improve quality but slow the run down."
        )
        beam_note = QtWidgets.QLabel()
        beam_note.setWordWrap(True)
        self._style_note_label(beam_note)
        options_form.addRow(
            "Beam Size",
            self._field_with_hint(self.benchmark_beam_size_spin, beam_note),
        )

        self.benchmark_language_combo = _WheelPassthroughComboBox()
        self.benchmark_language_combo.addItem("Auto", "auto")
        self.benchmark_language_combo.addItem("German", "de")
        self.benchmark_language_combo.addItem("English", "en")
        self.benchmark_language_combo.setToolTip(
            "Use Auto for supported models on unknown or mixed audio. "
            "Cohere uses German with Auto. Auto-only models ignore a fixed hint."
        )
        language_note = QtWidgets.QLabel()
        language_note.setWordWrap(True)
        self._style_note_label(language_note)
        options_form.addRow(
            "Language",
            self._field_with_hint(self.benchmark_language_combo, language_note),
        )

        self.benchmark_warmup_checkbox = QtWidgets.QCheckBox(
            "Run one warmup pass before measurements"
        )
        self.benchmark_warmup_checkbox.setToolTip(
            "Runs one complete, unmeasured transcription after model loading to "
            "prime runtime compilation, kernels, and first-run caches. Model "
            "load time is still measured separately."
        )
        warmup_note = QtWidgets.QLabel(
            "Enable for steady-state comparisons; disable to include first-use "
            "inference overhead in the measured runs."
        )
        warmup_note.setWordWrap(True)
        self._style_note_label(warmup_note)
        options_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(self.benchmark_warmup_checkbox, warmup_note),
        )

        self.benchmark_vad_checkbox = QtWidgets.QCheckBox(
            "Enable VAD filtering where supported"
        )
        self.benchmark_vad_checkbox.setToolTip(
            "Voice activity detection skips audio without speech where supported, "
            "changing the benchmark workload."
        )
        vad_note = QtWidgets.QLabel()
        vad_note.setWordWrap(True)
        self._style_note_label(vad_note)
        options_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(self.benchmark_vad_checkbox, vad_note),
        )
        setup_layout.addWidget(self.benchmark_options_box)
        self._set_benchmark_options_visible(False)
        # The options that reach only some runtimes: each note names the
        # selected models it changes (`_refresh_benchmark_option_scopes`).
        # Runs and warm-up reach every model and keep a fixed note.
        # ONNX Device names what the other runtimes do instead of pointing at
        # a setting: the benchmark always passes device="auto" to
        # CTranslate2, and onnx-asr and Granite CTC are CPU only.
        onnx_device_others = (
            "Whisper models pick their device themselves (CUDA if present, "
            "otherwise CPU); Parakeet, Fluid Speech Pro and Granite Speech 5.0 "
            "TurboCTC always run on the CPU."
        )
        self._benchmark_option_scopes = {
            "compute_type": _BenchmarkOptionScope(
                self.benchmark_compute_type_combo,
                compute_type_note,
                "Precision of the Whisper models: int8 is usually fastest, "
                "float32 slowest but safest.",
                "Only Whisper models use it; the ONNX models have a fixed precision.",
            ),
            "onnx_device": _BenchmarkOptionScope(
                self.benchmark_webgpu_device_combo,
                webgpu_device_note,
                "A run that measures a model on more than one device also "
                "decides which one Auto starts with in Settings > Models.",
                "Only Cohere, Granite 5.0 2B and Nemotron use it. "
                + onnx_device_others,
                onnx_device_others,
            ),
            "beam_size": _BenchmarkOptionScope(
                self.benchmark_beam_size_spin,
                beam_note,
                "Decoder search width of the Whisper models.",
                "Only Whisper models use it.",
            ),
            "language": _BenchmarkOptionScope(
                self.benchmark_language_combo,
                language_note,
                "Language hint for decoding. Auto uses the model's default.",
                "The selected models detect the language themselves (Auto only).",
            ),
            "vad_filter": _BenchmarkOptionScope(
                self.benchmark_vad_checkbox,
                vad_note,
                "Filtering can speed up recordings with pauses.",
                "Only Whisper models and Nemotron use it.",
            ),
        }

        # The one stretching item: spare height goes to the case table.
        setup_layout.addWidget(self._build_benchmark_plan_box(), 1)

        outer_layout.addWidget(scroll, 1)

        self.benchmark_window_status_label = QtWidgets.QLabel("")
        make_label_selectable(self.benchmark_window_status_label)
        self.benchmark_window_status_label.setWordWrap(True)
        # Reserve the area: every extra wrapped line of a failure message
        # otherwise took 16 px off the scroll viewport above it. Only a note
        # the reader asked for grows past it (`_set_benchmark_status`). The
        # minimum width as for the audio line: a path in an error is one
        # long word.
        self._reserve_dynamic_hint_height(self.benchmark_window_status_label)
        self.benchmark_window_status_label.setMinimumWidth(1)
        outer_layout.addWidget(self.benchmark_window_status_label)

        # A fixed footer, outside the scrolling content. Inside it the row sat
        # under everything that changes height: "Show Run Options" pushed Run
        # Benchmark 295 px down, out of the 812 px viewport of the default
        # window; a 13th model moved it 20 px; and with twelve models its lower
        # 19 px already needed a scroll at the default size.
        benchmark_actions = QtWidgets.QHBoxLayout()
        self._configure_button_row(benchmark_actions)
        self.run_benchmark_button = QtWidgets.QPushButton("Run Benchmark")
        self.run_benchmark_button.clicked.connect(self._run_local_benchmark)
        self.cancel_benchmark_button = QtWidgets.QPushButton("Cancel Benchmark")
        self.cancel_benchmark_button.setEnabled(False)
        self.cancel_benchmark_button.clicked.connect(self._cancel_local_benchmark)
        self.show_benchmark_results_button = QtWidgets.QPushButton("Show Results")
        self.show_benchmark_results_button.setEnabled(False)
        self.show_benchmark_results_button.setToolTip(
            "Open the run that just finished in its results window and "
            "select it in Benchmark History."
        )
        self.show_benchmark_results_button.clicked.connect(
            self._show_last_benchmark_results
        )
        benchmark_actions.addWidget(self.run_benchmark_button)
        benchmark_actions.addWidget(self.cancel_benchmark_button)
        benchmark_actions.addStretch(1)
        benchmark_actions.addWidget(self.show_benchmark_results_button)
        outer_layout.addLayout(benchmark_actions)

        self._refresh_benchmark_plan_from_widgets()

    def _build_benchmark_plan_box(self) -> QtWidgets.QGroupBox:
        """The always-visible case list: what will run, and how far a run got.

        Always visible, never appearing or disappearing, because the Run/Cancel
        row sits directly under it and a group that comes and goes would move
        those buttons under the cursor.
        """
        cases_box = QtWidgets.QGroupBox("Cases")
        cases_layout = QtWidgets.QVBoxLayout(cases_box)
        cases_layout.setContentsMargins(10, 10, 10, 10)
        cases_layout.setSpacing(6)

        self.benchmark_plan_caption_label = QtWidgets.QLabel("0 cases will run")
        self._style_note_label(self.benchmark_plan_caption_label)
        # One line's height, measured before word wrap is on: a wrapped
        # label's size hint is several lines (66 px against 21 at 9 pt), which
        # made the bar and the caption row that tall.
        caption_height = self.benchmark_plan_caption_label.sizeHint().height()
        # Wraps rather than widening the page: on one line at 13.5 pt the
        # idle caption scrolled the window at its 680 px minimum sideways by
        # 49 px. Idle, it changes only with the
        # reader's own clicks; during a run it never gets shorter (see
        # `_refresh_benchmark_plan_caption`), so the table does not jump.
        self.benchmark_plan_caption_label.setWordWrap(True)
        self.benchmark_plan_caption_label.setMinimumWidth(1)
        # A one-line minimum, so the layout never takes a wrapped label's
        # minimumSizeHint; a second line comes from the label's height for
        # its width.
        self._benchmark_caption_line_height = caption_height
        self.benchmark_plan_caption_label.setMinimumHeight(caption_height)
        # The whole run's progress, beside the line that names the running
        # case and the elapsed time. One line high, so the row is as tall
        # with the bar hidden as with it shown, and kept in place when hidden.
        self.benchmark_window_progress_bar = QtWidgets.QProgressBar()
        self.benchmark_window_progress_bar.setFormat("%v / %m cases")
        self.benchmark_window_progress_bar.setFixedSize(
            _BENCHMARK_PROGRESS_BAR_WIDTH_PX, caption_height
        )
        retain = self.benchmark_window_progress_bar.sizePolicy()
        retain.setRetainSizeWhenHidden(True)
        self.benchmark_window_progress_bar.setSizePolicy(retain)
        self.benchmark_window_progress_bar.hide()
        caption_row = QtWidgets.QHBoxLayout()
        caption_row.setContentsMargins(0, 0, 0, 0)
        caption_row.addWidget(self.benchmark_plan_caption_label, 1)
        caption_row.addWidget(self.benchmark_window_progress_bar)
        cases_layout.addLayout(caption_row)

        table = _MinimumPreferringTable(0, len(_BENCHMARK_PLAN_COLUMNS))
        self.benchmark_plan_table = table
        table.setHorizontalHeaderLabels(list(_BENCHMARK_PLAN_COLUMNS))
        table.setStyleSheet(_BENCHMARK_RESULT_SURFACE_STYLESHEET)
        table.verticalHeader().setVisible(False)
        row_height = compact_table_row_height(table)
        table.verticalHeader().setMinimumSectionSize(row_height)
        table.verticalHeader().setDefaultSectionSize(row_height)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setTabKeyNavigation(False)
        table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        # By row, not by pixel: per pixel a wheel notch moved 17 px against
        # 20 px rows, so the list stopped with the top row cut in half.
        table.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerItem)
        plan_header = table.horizontalHeader()
        for column in range(_BENCHMARK_PLAN_STATUS_COLUMN):
            plan_header.setSectionResizeMode(
                column, QtWidgets.QHeaderView.ResizeToContents
            )
        plan_header.setStretchLastSection(True)
        _keep_vertical_scrollbar_beside_rows(table)
        # The window's flexible part: it grows and shrinks with the window
        # down to a few rows, and only below that does the content scroll.
        # It was fixed at six rows (157 px at 9 pt) whatever the window's
        # size, so eight cases always needed its scroll bar.
        table.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
        )
        table.setMinimumHeight(
            self._benchmark_plan_table_height(_BENCHMARK_PLAN_MINIMUM_ROWS)
        )
        cases_layout.addWidget(table, 1)

        # Counts the running case's time in its Status cell. A large model's
        # case takes a minute or more, and a row reading "Running..." all
        # that time could not tell a working run from a stuck one. The cell
        # is in the stretching last column, so the count moves nothing. The
        # same tick counts the whole run's time on the caption line.
        self._benchmark_case_started_at: float | None = None
        self._benchmark_run_started_at: float | None = None
        self._benchmark_plan_phase = _BENCHMARK_PLAN_PHASE_STARTING
        self._benchmark_plan_finished_rows: set[int] = set()
        self._benchmark_case_timer = QtCore.QTimer(self)
        self._benchmark_case_timer.setInterval(_BENCHMARK_RUNNING_TICK_MS)
        self._benchmark_case_timer.timeout.connect(self._tick_benchmark_running_case)

        # The three controls the plan is computed from. The model list is also
        # connected to `_update_benchmark_actions`; these are separate
        # connections so the plan has exactly one writer of its own.
        self.benchmark_models_list.itemChanged.connect(
            lambda _item: self._refresh_benchmark_plan_from_widgets()
        )
        self.benchmark_webgpu_device_combo.currentIndexChanged.connect(
            lambda _index: self._refresh_benchmark_plan_from_widgets()
        )
        self.benchmark_compute_type_combo.currentIndexChanged.connect(
            lambda _index: self._refresh_benchmark_plan_from_widgets()
        )
        return cases_box

    def _benchmark_plan_table_height(self, rows: int) -> int:
        """The case table's height when it shows exactly `rows` rows."""
        table = self.benchmark_plan_table
        return (
            table.horizontalHeader().sizeHint().height()
            + compact_table_row_height(table) * rows
            + table.frameWidth() * 2
        )

    def _fit_benchmark_window_to_case_rows(self) -> None:
        """Make a first-time window tall enough for the default case rows.

        Asked of the laid-out content, not guessed: the model list above the
        cases is as tall as the installed models, so a fixed default size
        left room for ten rows with three models and for four with twelve.
        Never past the screen, never smaller than the window already is.
        """
        window = self.benchmark_window
        window.ensurePolished()
        window.layout().activate()
        scroll = self.benchmark_setup_scroll
        content_layout = self.benchmark_setup_box.layout()
        content_height = content_layout.totalHeightForWidth(scroll.width())
        if content_height < 0:
            content_height = content_layout.totalSizeHint().height()
        wanted = (
            window.height()
            - scroll.height()
            + content_height
            + self._benchmark_plan_table_height(_BENCHMARK_PLAN_DEFAULT_ROWS)
            - self.benchmark_plan_table.minimumHeight()
        )
        available = self._available_dialog_size()
        if available.isValid():
            wanted = min(wanted, available.height())
        if wanted > window.height():
            window.resize(window.width(), wanted)

    def _planned_benchmark_cases_from_widgets(self) -> list[PlannedBenchmarkCase]:
        """The cases the current selection would run.

        `normalize_webgpu_benchmark_devices` rejects an unknown ONNX target,
        but every entry of that combo is a key of
        `LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS`, so this cannot raise into the
        Qt slots that call it.
        """
        return planned_benchmark_cases(
            self._selected_benchmark_model_names(),
            str(self.benchmark_webgpu_device_combo.currentData() or "auto"),
            _BENCHMARK_STANDARD_DEVICE,
            str(self.benchmark_compute_type_combo.currentData() or "int8"),
        )

    def _refresh_benchmark_plan_from_widgets(self) -> None:
        """Redraw the plan from the current selection, unless a run owns it.

        During a run the plan describes the options snapshotted at its start.
        The three controls are disabled then, but `_refresh_benchmark_model_list`
        still repopulates the model list when the local inventory changes, and
        redrawing here would wipe the Running/Done states already on screen.

        And only a plan that differs is redrawn: the same list rebuild runs
        when the Run Benchmark window is reopened and when an inventory scan
        lands after the run, and both wiped a finished run's Done and Skipped
        states for a plan that was already on screen.
        """
        if not hasattr(self, "benchmark_plan_table"):
            return
        if self._active_benchmark_thread is not None:
            return
        planned = self._planned_benchmark_cases_from_widgets()
        if _benchmark_plan_sequence(planned) == self._benchmark_plan_sequence:
            return
        self._set_benchmark_plan_rows(planned)

    def _set_benchmark_plan_rows(
        self,
        planned: list[PlannedBenchmarkCase],
    ) -> None:
        """The single writer of the case list's rows and its caption."""
        self._benchmark_plan_sequence = _benchmark_plan_sequence(planned)
        self._benchmark_plan_finished_rows = set()
        self._stop_benchmark_running_case()
        table = self.benchmark_plan_table
        table.setRowCount(len(planned))
        for row, planned_case in enumerate(planned):
            values = [
                str(row + 1),
                # The name the model list above shows, not the settings id
                # ("Cohere Transcribe 03-2026", not "cohere-transcribe-03-2026").
                local_model_short_label(planned_case.model),
                # This PC's answer where it is known before the model loads
                # (`local_runtime_support.expected_device`), else the target.
                planned_case.expected_device or planned_case.device_target,
                planned_case.display_compute_type,
                _BENCHMARK_PLAN_STATUS_PENDING,
            ]
            for column, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                item.setToolTip(value)
                table.setItem(row, column, item)
        self._benchmark_plan_count = len(planned)
        self._refresh_benchmark_plan_caption()

    def _refresh_benchmark_plan_caption(self) -> None:
        """The case count, plus what Run Benchmark is still waiting for.

        The Run button is greyed without a word of its own, so the line above
        the case list says what is missing. During a run it names the running
        case and its phase, and the time the whole run has taken. It gives no
        remaining time: a case takes from seconds to many minutes depending
        on the model, its device and the recording, so the cases done so far
        say nothing honest about the ones left.
        """
        count = getattr(self, "_benchmark_plan_count", 0)
        started = getattr(self, "_benchmark_run_started_at", None)
        label = self.benchmark_plan_caption_label
        if started is None:
            label.setMinimumHeight(self._benchmark_caption_line_height)
        elif label.isVisible():
            # The phase and the seconds change by themselves: a caption that
            # wrapped once keeps that height until the run ends.
            label.setMinimumHeight(label.height())
        if started is not None:
            elapsed = _benchmark_elapsed_text(time.monotonic() - started)
            index = self._benchmark_plan_running_index
            if index is not None:
                text = (
                    f"Case {index} of {count}: {self._benchmark_plan_phase} · "
                    f"{elapsed} elapsed"
                )
            else:
                done = len(self._benchmark_plan_finished_rows)
                text = f"{done} of {count} cases done · {elapsed} elapsed"
            self.benchmark_plan_caption_label.setText(text)
            return
        text = "1 case will run" if count == 1 else f"{count} cases will run"
        if self._active_benchmark_thread is None:
            audio_path = self._benchmark_audio_path()
            missing = []
            if not (audio_path and Path(audio_path).is_file()):
                missing.append("choose an audio file")
            if not self._selected_benchmark_model_names():
                missing.append("tick a model")
            if missing:
                text = f"{text}. To run, {' and '.join(missing)}."
        self.benchmark_plan_caption_label.setText(text)

    def _mark_benchmark_plan_case(self, index: int, status: str) -> None:
        """The single writer of one case's Status cell; `index` is 1-based."""
        row = int(index) - 1
        table = self.benchmark_plan_table
        if row < 0 or row >= table.rowCount():
            return
        item = table.item(row, _BENCHMARK_PLAN_STATUS_COLUMN)
        if item is None:
            item = QtWidgets.QTableWidgetItem()
            table.setItem(row, _BENCHMARK_PLAN_STATUS_COLUMN, item)
        item.setText(status)
        item.setToolTip(status)

    def _skip_unfinished_benchmark_plan_cases(self) -> None:
        """Mark every case that never delivered a result as skipped.

        Every row without a delivered case, pending or running: the case that
        was running when a cancel or a failure landed delivered no result
        either, and a row whose case event the parent could not read stayed
        running while the runner moved on. Counting rows past the last
        delivered case instead marked the model measured after such a row
        Skipped. Tracked by row, not read back from the cell, whose running
        text names a phase.
        """
        for row in range(self.benchmark_plan_table.rowCount()):
            if row not in self._benchmark_plan_finished_rows:
                self._mark_benchmark_plan_case(row + 1, _BENCHMARK_PLAN_STATUS_SKIPPED)

    def _pin_benchmark_history_columns(self) -> None:
        """Give the History list columns whose width no row can change.

        Recorded, Runs, Best RTF and Status were `ResizeToContents`, so the
        first "Completed with errors" took 59 px (9 pt) from the Audio and
        Models columns and a first two-digit date shift took 20 px more: the
        list moved whenever a run arrived. Each is now as wide as the larger of
        its header and the widest value it can hold (the widest digit in a
        date, four digits, a three-digit RTF, the longest status label).
        Audio gets a width of its own (a user can still drag it); Models
        stretches over the rest. Called from
        `SettingsDialog._reserve_feedback_button_widths`, after the table is a
        polished child of the styled dialog: its header padding comes from the
        stylesheet, and measured earlier the widths come out too small.
        """
        table = getattr(self, "benchmark_history_list", None)
        if table is None:
            return
        table.ensurePolished()
        header = table.horizontalHeader()
        header.ensurePolished()
        metrics = table.fontMetrics()
        # The item's margin on both sides, plus the pixel the grid line takes
        # from every column: without it the widest date and status lost their
        # last characters to an ellipsis, one pixel short (what
        # `QTableView.sizeHintForColumn` adds when the grid is shown).
        text_margin = 2 * (
            table.style().pixelMetric(QtWidgets.QStyle.PM_FocusFrameHMargin) + 1
        ) + (1 if table.showGrid() else 0)
        digit = max("0123456789", key=metrics.horizontalAdvance)
        widest_values = {
            _BENCHMARK_HISTORY_RECORDED_COLUMN: (
                f"{digit * 4}-{digit * 2}-{digit * 2} {digit * 2}:{digit * 2}"
            ),
            _BENCHMARK_HISTORY_RUNS_COLUMN: digit * 4,
            _BENCHMARK_HISTORY_BEST_RTF_COLUMN: f"{digit * 3}.{digit * 3}",
            _BENCHMARK_HISTORY_STATUS_COLUMN: max(
                BENCHMARK_STATUS_LABELS.values(), key=metrics.horizontalAdvance
            ),
        }
        for column, sample in widest_values.items():
            header.setSectionResizeMode(column, QtWidgets.QHeaderView.Fixed)
            header.resizeSection(
                column,
                max(
                    header.sectionSizeFromContents(column).width(),
                    metrics.horizontalAdvance(sample) + text_margin,
                ),
            )
        header.setSectionResizeMode(
            _BENCHMARK_HISTORY_AUDIO_COLUMN, QtWidgets.QHeaderView.Interactive
        )
        header.resizeSection(
            _BENCHMARK_HISTORY_AUDIO_COLUMN,
            _BENCHMARK_HISTORY_AUDIO_CHARACTERS * metrics.averageCharWidth()
            + text_margin,
        )

    def _pin_benchmark_header_row_height(self) -> None:
        """Match the status label and the bar to the button as it renders.

        The three share one row. The build measured the button before it was
        a polished child of the styled dialog, where its QSS box (min-height
        plus padding) is not applied yet: 26 px against the 34 it renders at,
        so the label and the bar sat 8 px short beside it. Called from
        `SettingsDialog._reserve_feedback_button_widths`, the place that
        already re-measures this button for the same reason.
        """
        button = getattr(self, "open_benchmark_window_button", None)
        if button is None:
            return
        height = button.sizeHint().height()
        self.benchmark_status_label.setFixedHeight(height)
        self.benchmark_progress_bar.setFixedHeight(height)

    def _set_benchmark_progress(self, done: int, total: int) -> None:
        """The single writer of the tab's and the Run window's progress bars.

        A total of zero is the idle state: the bars are hidden and their space
        is kept, so the labels beside them never move.
        """
        total = int(total)
        for bar in (self.benchmark_progress_bar, self.benchmark_window_progress_bar):
            if total <= 0:
                bar.hide()
                continue
            bar.setMaximum(total)
            bar.setValue(max(0, min(int(done), total)))
            bar.show()

    def _show_last_benchmark_results(self) -> None:
        """Show Results: the run that just finished, in its results window.

        The Run Benchmark window sits above its owner on Windows, so the
        Benchmark tab behind it is no place to show a result. This opens the
        run's own results window above both, and selects the run in History
        on the Benchmark tab (the user may have gone to another tab or row
        since). The Run window stays open with its state for the next run.
        """
        entry = self._last_finished_benchmark_entry
        if entry is None or self._active_benchmark_thread is not None:
            return
        if self.isMinimized():
            # A window owned by a minimized one is hidden with it.
            self.showNormal()
        self.tabs.setCurrentIndex(self._benchmark_tab_index)
        key = entry.identity_key()
        if not self._benchmark_run_is_shown(key):
            row = self._benchmark_history_row_of(key)
            if row is None:
                # Deleted from History, or an unsaved run the user discarded.
                self._last_finished_benchmark_entry = None
                self._set_benchmark_status(
                    "That run is no longer available.", "#b26a00"
                )
                self._update_benchmark_actions()
                return
            # The selection loads the run. It never asks about an unsaved
            # shown run here: that can only be the last finished one, which
            # is the run being shown.
            self.benchmark_history_list.setCurrentRow(row)
        self._open_benchmark_results_window(entry)

    def _benchmark_run_is_shown(self, key: tuple[str, str, str]) -> bool:
        shown = self._current_benchmark_entry
        return shown is not None and shown.identity_key() == key

    def _benchmark_history_row_of(self, key: tuple[str, str, str]) -> int | None:
        table = self.benchmark_history_list
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            candidate = item.data(QtCore.Qt.UserRole) if item is not None else None
            if (
                isinstance(candidate, BenchmarkHistoryEntry)
                and candidate.identity_key() == key
            ):
                return row
        return None

    def _open_benchmark_window(self) -> None:
        """Show the benchmark window, raising the existing one if already open."""
        window = self.benchmark_window
        self._refresh_benchmark_model_list()
        if not self._benchmark_window_prefilled:
            self._benchmark_window_prefilled = True
            self._prefill_benchmark_window_from_last_run()
        if not self._benchmark_window_fitted:
            # Once: after that the window keeps the size the user gave it.
            self._benchmark_window_fitted = True
            if not window.restore_remembered_size():
                self._fit_benchmark_window_to_case_rows()
        window.show_or_restore()
        window.raise_()
        window.activateWindow()

    def _prefill_benchmark_window_from_last_run(self) -> None:
        """The first open of a session starts from the newest stored run.

        Benchmark History is already on disk, so it is what carries the
        choices across a restart; no setting of its own is needed. Only the
        Run Options and the audio file (when the field is empty and the file
        still exists): the models keep the first fill's every-model default,
        and Run Again... is what restores a run's model selection. A run that
        measured nothing is not in History and so is not what this restores.
        """
        if self._active_benchmark_thread is not None:
            return
        newest = self._benchmark_history_store.recent_entries(1)
        if not newest:
            return
        options = newest[0].options
        self._apply_benchmark_run_options(options)
        if (
            not self._benchmark_audio_path()
            and options.audio_path
            and Path(options.audio_path).is_file()
        ):
            self._set_benchmark_audio_path(options.audio_path)

    def _run_benchmark_subject_again(self) -> None:
        entry = self._benchmark_subject_entry()
        if entry is not None:
            self._run_benchmark_again(entry)

    def _run_benchmark_again(self, entry: BenchmarkHistoryEntry) -> None:
        """Run Again...: the Run window with *entry*'s choices, not started.

        The audio file, the Run Options and the model selection are filled in
        and stay editable. A model the list does not offer is left out and
        named on the status line: a retired one with its successor (never
        substituted, as a selected local model never is), any other as not
        installed.
        """
        if self._active_benchmark_thread is not None:
            return
        options = entry.options
        # The list first: its first fill checks every model and would undo the
        # selection made below.
        self._refresh_benchmark_model_list()
        # And no first-open fill from the newest run over these choices.
        self._benchmark_window_prefilled = True
        self._apply_benchmark_run_options(options)
        if options.audio_path:
            self._set_benchmark_audio_path(options.audio_path)
        left_out = self._check_only_benchmark_models(options.model_names)
        self._set_benchmark_options_visible(True)
        self._open_benchmark_window()
        created = _benchmark_created_label(entry.created_at)
        if left_out:
            self._set_benchmark_status(
                f"Filled in from the run of {created}. Left out: "
                f"{', '.join(left_out)}.",
                "#b26a00",
                asked_for=True,
            )
        else:
            self._set_benchmark_status(
                f"Filled in from the run of {created}. Nothing starts until "
                "you click Run Benchmark.",
                "#555",
                asked_for=True,
            )

    def _apply_benchmark_run_options(self, options: BenchmarkOptions) -> None:
        """Set the Run Options controls to what *options* stored.

        A choice no combo offers (an ONNX target list no choice expands to,
        a language the combo lacks) leaves that combo as it is; a number
        outside a spin box's range is set to its nearest bound (beam size 99
        becomes 10, runs 0 becomes 1).
        """
        compute_index = self.benchmark_compute_type_combo.findData(options.compute_type)
        if compute_index >= 0:
            self.benchmark_compute_type_combo.setCurrentIndex(compute_index)
        device_combo = self.benchmark_webgpu_device_combo
        for index in range(device_combo.count()):
            # Stored expanded ("all" as webgpu, dml, cpu), so compared expanded.
            if normalize_webgpu_benchmark_devices(
                str(device_combo.itemData(index))
            ) == list(options.webgpu_devices):
                device_combo.setCurrentIndex(index)
                break
        self.benchmark_runs_spin.setValue(options.runs)
        self.benchmark_beam_size_spin.setValue(options.beam_size)
        language_index = self.benchmark_language_combo.findData(options.language)
        if language_index >= 0:
            self.benchmark_language_combo.setCurrentIndex(language_index)
        self.benchmark_vad_checkbox.setChecked(options.vad_filter)
        self.benchmark_warmup_checkbox.setChecked(options.warmup)
        self._refresh_benchmark_plan_from_widgets()

    def _check_only_benchmark_models(self, model_names: list[str]) -> list[str]:
        """Tick exactly *model_names*; return the ones the list lacks, named.

        "Not installed" only for a model today's roster offers: the others
        cannot be installed any more, whether or not they have a successor.
        """
        wanted = set(model_names)
        offered = self._set_benchmark_model_checks(lambda name: name in wanted)
        left_out: list[str] = []
        for name in model_names:
            if name in offered:
                continue
            successor = RETIRED_LOCAL_MODEL_SUCCESSORS.get(name)
            label = local_model_short_label(name)
            if successor is not None:
                left_out.append(
                    f"{label} (no longer offered; its successor is "
                    f"{local_model_short_label(successor)})"
                )
            elif name not in VALID_MODEL_SIZES:
                left_out.append(f"{label} (no longer offered)")
            else:
                left_out.append(f"{label} (not installed)")
        return left_out

    def _refresh_benchmark_model_list(
        self,
        cached: list[str] | None = None,
    ) -> None:
        if not hasattr(self, "benchmark_models_list"):
            return
        cached = self._known_cached_models(cached)

        # A model the list already showed keeps its check state. On the first
        # fill every model starts checked; one that appears later (a download
        # finishing) starts unchecked, so a rebuild during or after a run
        # leaves the plan -- and the case states on screen -- as they were.
        previous_states: dict[str, bool] = {}
        for row in range(self.benchmark_models_list.count()):
            item = self.benchmark_models_list.item(row)
            previous_states[str(item.data(QtCore.Qt.UserRole) or "")] = (
                item.checkState() == QtCore.Qt.Checked
            )
        current_item = self.benchmark_models_list.currentItem()
        current_model = (
            str(current_item.data(QtCore.Qt.UserRole) or "")
            if current_item is not None
            else ""
        )
        scroll_value = self.benchmark_models_list.verticalScrollBar().value()

        restored_current_item: QtWidgets.QListWidgetItem | None = None
        self.benchmark_models_list.setUpdatesEnabled(False)
        self.benchmark_models_list.blockSignals(True)
        try:
            self.benchmark_models_list.clear()
            for model_name in cached:
                item = QtWidgets.QListWidgetItem(self._model_label(model_name))
                item.setData(QtCore.Qt.UserRole, model_name)
                item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
                item.setCheckState(
                    QtCore.Qt.Checked
                    if previous_states.get(model_name, not previous_states)
                    else QtCore.Qt.Unchecked
                )
                self._apply_compact_list_item_size(self.benchmark_models_list, item)
                self.benchmark_models_list.addItem(item)
                if model_name == current_model:
                    restored_current_item = item
        finally:
            self.benchmark_models_list.blockSignals(False)
            self.benchmark_models_list.setUpdatesEnabled(True)

        if restored_current_item is not None:
            self.benchmark_models_list.setCurrentItem(
                restored_current_item,
                QtCore.QItemSelectionModel.NoUpdate,
            )
        restore_vertical_scrollbar(self.benchmark_models_list, scroll_value)
        # The rebuild above runs with the list's signals blocked, so the plan
        # would otherwise not learn that the checked models changed with it.
        self._refresh_benchmark_plan_from_widgets()

        visible_rows = min(max(self.benchmark_models_list.count(), 1), 4)
        self.benchmark_models_list.setMinimumHeight(
            self._minimum_list_height_for_rows(
                self.benchmark_models_list,
                visible_rows,
            )
        )
        self._update_benchmark_actions()

    def _selected_benchmark_model_names(self) -> list[str]:
        """The checked models, in list order."""
        if not hasattr(self, "benchmark_models_list"):
            return []
        names: list[str] = []
        for row in range(self.benchmark_models_list.count()):
            item = self.benchmark_models_list.item(row)
            name = str(item.data(QtCore.Qt.UserRole) or "").strip()
            if name and item.checkState() == QtCore.Qt.Checked:
                names.append(name)
        return names

    def _set_all_benchmark_models_checked(self, checked: bool) -> None:
        """Check or uncheck every model, then refresh the plan once."""
        self._set_benchmark_model_checks(lambda _name: checked)

    def _set_benchmark_model_checks(self, wanted: Callable[[str], bool]) -> set[str]:
        """Check the models *wanted* accepts, uncheck the rest, refresh once.

        Returns every model the list offers.
        """
        models = self.benchmark_models_list
        offered: set[str] = set()
        # Blocked, or every row's `itemChanged` would recompute the plan.
        models.blockSignals(True)
        try:
            for row in range(models.count()):
                item = models.item(row)
                name = str(item.data(QtCore.Qt.UserRole) or "")
                offered.add(name)
                item.setCheckState(
                    QtCore.Qt.Checked if wanted(name) else QtCore.Qt.Unchecked
                )
        finally:
            models.blockSignals(False)
        models.viewport().update()
        self._update_benchmark_actions()
        self._refresh_benchmark_plan_from_widgets()
        return offered

    def _set_benchmark_audio_path(self, path: str) -> None:
        self.benchmark_audio_edit.setText(str(path or "").strip())
        # `setText` emits no `textChanged` for an unchanged text.
        self._update_benchmark_audio_status()

    def _benchmark_audio_path(self) -> str:
        """The audio field's path as the run uses it.

        Without surrounding whitespace and double quotes: Explorer's "Copy as
        path" wraps the path in quotes, and the quoted text is no file, so a
        pasted path read "File not found" for a file that exists.
        """
        return self.benchmark_audio_edit.text().strip().strip('"').strip()

    def _update_benchmark_audio_status(self) -> None:
        """The single writer of the line under the audio field.

        Derived from the field on every edit, so a typed path that is not a
        file says so: the line used to change only through the two buttons,
        and a mistyped path left "No audio sample selected." beside a
        disabled Run button with nothing saying why.
        """
        selected = self._benchmark_audio_path()
        if not selected:
            text, color = "No audio sample selected.", "#555"
        elif Path(selected).is_file():
            text, color = f"Selected: {selected}", "#1b5e20"
        else:
            text, color = f"File not found: {selected}", "#b71c1c"
        label = self.benchmark_audio_status_label
        label.setText(text)
        # The reserved two lines can be too few for a deep path.
        label.setToolTip(text)
        label.setStyleSheet(f"color: {color};")
        self._update_benchmark_actions()

    def _choose_benchmark_audio_file(self) -> None:
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select benchmark audio file",
            self._recordings_file_dialog_dir(),
            "Audio files (*.wav *.mp3 *.m4a *.flac *.ogg *.opus *.webm);;All files (*)",
        )
        if path:
            self._set_benchmark_audio_path(path)

    def _use_last_recording_for_benchmark(self) -> None:
        path = self._last_recording_store.selectable_path(
            self._archived_recordings_dir_for_selection()
        )
        if path is None:
            self._set_benchmark_status(
                "No last recording is currently available.",
                "#b71c1c",
            )
            return
        self._set_benchmark_audio_path(str(path))
        self._set_benchmark_status(
            "Last recording loaded for benchmarking.",
            "#555",
        )

    def _set_benchmark_status(
        self, text: str, color: str, *, asked_for: bool = False
    ) -> None:
        """Update every visible benchmark status label from one place.

        The tab's header status label is always present; the pop-out
        window's own status label only exists while the window has been
        built (always true after ``_build_benchmark_window`` runs, but the
        ``hasattr`` guard keeps this safe to call before that or in tests
        that build a bare mixin instance).

        The window's label keeps its two reserved lines, so a run's failure
        arriving later moves nothing, and the whole text is on hover. A note
        the reader's own click produced (*asked_for*, Run Again) takes the
        lines it needs instead: the note of a run with fourteen models
        needed 168 px at 13.5 pt and got 58.
        """
        style = f"color: {color};"
        if hasattr(self, "benchmark_status_label"):
            self.benchmark_status_label.setText(text)
            self.benchmark_status_label.setStyleSheet(style)
        if hasattr(self, "benchmark_window_status_label"):
            label = self.benchmark_window_status_label
            label.setText(text)
            label.setStyleSheet(style)
            reserved = self._dynamic_hint_height(label, None)
            label.setMinimumHeight(reserved)
            # 16777215 is Qt's QWIDGETSIZE_MAX: no maximum.
            label.setMaximumHeight(16777215 if asked_for else reserved)
            label.setToolTip("" if asked_for else text)

    def _set_benchmark_options_visible(self, visible: bool) -> None:
        if hasattr(self, "benchmark_options_box"):
            self.benchmark_options_box.setVisible(bool(visible))
        if hasattr(self, "benchmark_options_toggle"):
            self.benchmark_options_toggle.setChecked(bool(visible))
            self.benchmark_options_toggle.setText(
                "▾  Hide Run Options" if visible else "▸  Show Run Options"
            )

    def _expand_benchmark_results_area(self) -> None:
        if not hasattr(self, "benchmark_main_splitter"):
            return
        self.benchmark_main_splitter.setSizes([220, 420])

    def _update_benchmark_actions(self) -> None:
        if not hasattr(self, "run_benchmark_button"):
            return

        busy = self._active_benchmark_thread is not None
        # Both captions were reserved at build time, so this swap moves
        # nothing; both open or raise the same "Run Benchmark" window, which
        # is where the case list lives.
        self.open_benchmark_window_button.setText(
            _BENCHMARK_RUN_BUTTON_BUSY_TEXT if busy else _BENCHMARK_RUN_BUTTON_IDLE_TEXT
        )
        audio_path = self._benchmark_audio_path()
        has_audio = bool(audio_path) and Path(audio_path).is_file()
        has_models = bool(self._selected_benchmark_model_names())

        self.benchmark_audio_edit.setEnabled(not busy)
        self.benchmark_audio_browse_button.setEnabled(not busy)
        self.benchmark_audio_last_button.setEnabled(not busy)
        self.benchmark_models_list.setEnabled(not busy)
        self.benchmark_select_all_button.setEnabled(not busy)
        self.benchmark_deselect_all_button.setEnabled(not busy)
        self.refresh_benchmark_models_button.setEnabled(not busy)
        self.benchmark_runs_spin.setEnabled(not busy)
        self.benchmark_warmup_checkbox.setEnabled(not busy)
        self._refresh_benchmark_option_scopes(busy=busy)
        self.run_benchmark_button.setEnabled((not busy) and has_audio and has_models)
        self._refresh_benchmark_plan_caption()
        self.cancel_benchmark_button.setEnabled(
            busy
            and self._benchmark_cancel_event is not None
            and not self._benchmark_cancel_event.is_set()
        )
        self.show_benchmark_results_button.setEnabled(
            (not busy) and self._last_finished_benchmark_entry is not None
        )
        self._update_benchmark_action_row()

    def _refresh_benchmark_option_scopes(self, *, busy: bool) -> None:
        """Say next to each option which selected models it changes.

        An option none of them uses is disabled and its note says why; with
        nothing ticked the notes only say what the option does. Rewritten on
        every tick, so a note's height follows the reader's own click.
        """
        selected = self._selected_benchmark_model_names()
        for option, scope in self._benchmark_option_scopes.items():
            affected = [
                local_model_short_label(name)
                for name in selected
                if benchmark_option_applies(option, name)
            ]
            if not selected:
                text = scope.about
            elif not affected:
                text = f"No selected model uses this. {scope.unused}"
            elif len(affected) == len(selected):
                text = f"{scope.about} Affects all selected models."
            else:
                text = f"{scope.about} Affects {', '.join(affected)}."
                if scope.others:
                    text = f"{text} {scope.others}"
            scope.note.setText(text)
            scope.control.setEnabled((not busy) and (not selected or bool(affected)))

    def _benchmark_result_is_shown(self) -> bool:
        """Whether Results shows a run: a stored entry or a run's cases."""
        return self._current_benchmark_entry is not None or bool(
            getattr(self, "_current_benchmark_cases", None)
        )

    def _clear_loaded_benchmark_result(self) -> None:
        """Clear Loaded: asks first when the shown run is in no history row."""
        if self._may_replace_shown_benchmark_result(
            "Clear Results and discard the shown run?"
        ):
            self._clear_benchmark_results()

    def _clear_benchmark_results(self) -> None:
        # The History selection names the run on show, so it goes too.
        self._deselect_benchmark_history()
        self._benchmark_shown_entry_unsaved = False
        self._current_benchmark_cases = []
        self._current_benchmark_entry = None
        self._current_benchmark_options = None
        self._current_benchmark_environment = None
        # Through the panel, not `setRowCount(0)`: the cases it holds are what
        # a later header click re-renders from, so clearing only the rows would
        # bring the cleared result back on the next sort.
        self.benchmark_results_panel.clear()
        self._set_benchmark_status("", "#555")
        self._update_benchmark_actions()
        self._show_benchmark_empty_state_if_idle()

    def _show_benchmark_empty_state_if_idle(self) -> None:
        """With nothing shown, Results says how to show something.

        Only while nothing is loaded and no run is active: a loaded result or
        a running benchmark owns the view. Without history it says how to
        start (a first visit was two empty tables); with history, that a
        row shows its run (after Clear Loaded or a delete it was two empty
        tables again).
        """
        if not hasattr(self, "benchmark_history_list"):
            return
        if getattr(self, "_current_benchmark_cases", None):
            return
        if getattr(self, "_current_benchmark_entry", None) is not None:
            return
        if getattr(self, "_active_benchmark_thread", None) is not None:
            return
        if self.benchmark_history_list.rowCount() > 0:
            self.benchmark_summary_text.show_empty_state(
                "Select a run in Benchmark History to see its results here."
            )
            return
        self.benchmark_summary_text.show_empty_state(
            "No benchmark yet. Click Run Benchmark... to measure your "
            "downloaded models on one recording."
        )

    def _benchmark_summary(
        self,
        cases: list[BenchmarkCase],
        *,
        status: str,
        options: BenchmarkOptions | None = None,
        environment: BenchmarkEnvironment | None = None,
    ) -> str:
        selected_options = options or self._current_benchmark_options
        selected_environment = environment or self._current_benchmark_environment
        details = (
            selected_options.summary_details(status=_benchmark_status_text(status))
            if selected_options is not None
            else {"Status": _benchmark_status_text(status)}
        )
        return format_benchmark_summary(
            cases,
            details=details,
            environment=selected_environment,
        )

    def _benchmark_options_from_widgets(
        self,
        *,
        audio_path: str,
        model_names: list[str],
        compute_type: str,
        webgpu_devices: list[str],
        run_count: int,
        beam_size: int,
        language_value: str,
        use_vad: bool,
        warmup: bool,
        model_dir: str,
    ) -> BenchmarkOptions:
        audio = Path(audio_path)
        return BenchmarkOptions(
            audio_path=str(audio),
            audio_name=audio.name,
            model_names=model_names,
            device=_BENCHMARK_STANDARD_DEVICE,
            compute_type=compute_type,
            webgpu_devices=webgpu_devices,
            runs=run_count,
            beam_size=beam_size,
            language=language_value,
            vad_filter=use_vad,
            warmup=warmup,
            threads=0,
            model_dir=model_dir,
        )

    def _cancel_local_benchmark(self) -> None:
        if self._benchmark_cancel_event is None:
            return
        self._benchmark_cancel_event.set()
        self._set_benchmark_status(
            "Canceling benchmark after the current step...",
            "#b26a00",
        )
        self._update_benchmark_actions()

    def _run_local_benchmark(self) -> None:
        if self._active_benchmark_thread is not None:
            return

        audio_path = self._benchmark_audio_path()
        if not audio_path or not Path(audio_path).is_file():
            self._set_benchmark_status(
                "Choose a valid audio file before starting the benchmark.",
                "#b71c1c",
            )
            return

        model_names = self._selected_benchmark_model_names()
        if not model_names:
            self._set_benchmark_status(
                "Select at least one installed model for the benchmark.",
                "#b71c1c",
            )
            return

        language_value = str(self.benchmark_language_combo.currentData() or "auto")
        if not self._may_replace_shown_benchmark_result(
            "Start the benchmark and discard the shown run?"
        ):
            return
        self._set_benchmark_status("Running benchmark...", "#555")
        compute_type = str(self.benchmark_compute_type_combo.currentData() or "int8")
        webgpu_devices = normalize_webgpu_benchmark_devices(
            str(self.benchmark_webgpu_device_combo.currentData() or "auto")
        )
        run_count = int(self.benchmark_runs_spin.value())
        beam_size = int(self.benchmark_beam_size_spin.value())
        use_vad = self.benchmark_vad_checkbox.isChecked()
        warmup = self.benchmark_warmup_checkbox.isChecked()
        model_dir = self.model_dir_edit.text().strip()
        options = self._benchmark_options_from_widgets(
            audio_path=audio_path,
            model_names=model_names,
            compute_type=compute_type,
            webgpu_devices=webgpu_devices,
            run_count=run_count,
            beam_size=beam_size,
            language_value=language_value,
            use_vad=use_vad,
            warmup=warmup,
            model_dir=model_dir,
        )
        # The run owns Results from here, so no row may stay highlighted as
        # if it were shown; and a row left selected through a refused thread
        # start could not be clicked back into Results (no selection change).
        self._deselect_benchmark_history()
        self._current_benchmark_cases = []
        self._current_benchmark_entry = None
        self._last_finished_benchmark_entry = None
        self._benchmark_shown_entry_unsaved = False
        self._current_benchmark_options = options
        self._current_benchmark_environment = None
        cancel_event = threading.Event()
        self._benchmark_cancel_event = cancel_event
        # From the values snapshotted above, not from the widgets: this is the
        # run's own plan and nothing may redraw it while the run owns it.
        planned = planned_benchmark_cases(
            model_names,
            webgpu_devices,
            _BENCHMARK_STANDARD_DEVICE,
            compute_type,
        )
        self._set_benchmark_plan_rows(planned)
        self._set_benchmark_progress(0, len(planned))
        self._benchmark_run_started_at = time.monotonic()
        self._benchmark_case_timer.start()
        # The live view from the first moment, as after each case: "Running",
        # nothing completed yet, the Model column already as wide as the
        # longest planned name.
        self.benchmark_results_panel.begin_run(
            self._benchmark_summary([], status="running", options=options),
            [planned_case.model for planned_case in planned],
        )
        self._update_benchmark_actions()

        def _progress(text: str) -> None:
            _emit_background_signal(self, "benchmark_progress", text)

        def _run() -> None:
            completed_cases: list[BenchmarkCase] = []
            environment: BenchmarkEnvironment | None = None
            emitted = False

            def _finish(
                success: bool,
                summary: str,
                status: str,
                cases: list[BenchmarkCase],
                error: str = "",
            ) -> None:
                nonlocal emitted
                emitted = True
                payload: dict[str, object] = {
                    "cases": cases,
                    "options": options,
                    "status": status,
                }
                if environment is not None:
                    payload["environment"] = environment
                if error:
                    # Separate from the summary because they go to different
                    # places: the summary is what History stores, the error is
                    # what the status line says.
                    payload["error"] = error
                _emit_background_signal(
                    self, "benchmark_finished", success, summary, payload
                )

            def _case_finished(case: BenchmarkCase) -> None:
                completed_cases.append(case)
                _emit_background_signal(self, "benchmark_case_finished", case)

            def _is_canceled() -> bool:
                return cancel_event.is_set()

            try:
                environment = collect_benchmark_environment()
                self._current_benchmark_environment = environment
                # Shutdown may arrive while environment metadata is still being
                # collected. Do not launch a new benchmark child process after
                # cancellation has already been requested.
                if cancel_event.is_set():
                    raise BenchmarkCancelled("Benchmark canceled.")
                cases = _facade().run_benchmark_cases(
                    audio_path=audio_path,
                    model_names=model_names,
                    device=_BENCHMARK_STANDARD_DEVICE,
                    compute_type=compute_type,
                    runs=run_count,
                    beam_size=beam_size,
                    language=None if language_value == "auto" else language_value,
                    vad_filter=use_vad,
                    warmup=warmup,
                    threads=0,
                    model_dir=model_dir,
                    webgpu_devices=webgpu_devices,
                    progress_callback=_progress,
                    case_callback=_case_finished,
                    cancel_check=_is_canceled,
                )
            except BenchmarkCancelled:
                _finish(
                    True,
                    self._benchmark_summary(
                        completed_cases,
                        status="canceled",
                        options=options,
                        environment=environment,
                    ),
                    "canceled",
                    completed_cases,
                )
                return
            except Exception as exc:
                # The cases already streamed are kept, exactly as the cancel
                # arm above keeps them. Passing `[]` discarded every model
                # already measured whenever the worker process died -- and
                # `benchmark_process` raises with a message that counts them,
                # so the run reported how much it was throwing away. The
                # Results table still showed those rows, but nothing reached
                # Benchmark History, Export stayed disabled and the Details
                # overview kept reading "Status: Running", contradicting two
                # on-screen promises that partial runs are saved.
                _finish(
                    False,
                    self._benchmark_summary(
                        completed_cases,
                        status="failed",
                        options=options,
                        environment=environment,
                    ),
                    "failed",
                    completed_cases,
                    error=exception_reason(exc),
                )
                return
            else:
                # An `else` clause, not code after the block: a `finally` runs
                # BEFORE anything that follows the statement, so the guard
                # below would have fired its failure emit first and the real
                # result would have arrived second, on every successful run.
                status = (
                    "completed_with_errors"
                    if any(case.error is not None for case in cases)
                    else "completed"
                )
                _finish(
                    True,
                    self._benchmark_summary(
                        cases,
                        status=status,
                        options=options,
                        environment=environment,
                    ),
                    status,
                    cases,
                )
            finally:
                if not emitted:
                    # `benchmark_finished` is the only way this thread hands
                    # control back to the UI: it is what clears
                    # `_active_benchmark_thread`, and while that is set the
                    # dialog counts as busy -- Run stays disabled, Cancel stays
                    # enabled, and `reload_from_store` is deferred, for the
                    # life of the app, because the settings dialog is never
                    # recreated. Anything the arms above cannot catch lands in
                    # exactly that state: a `BaseException`, or one of the
                    # `_benchmark_summary` calls inside the arms themselves.
                    # Nothing is computed here for the same reason.
                    # LOG004 asks for an `except` block around `.exception()`;
                    # this `finally` is only reached with `emitted` False
                    # while an exception is propagating, so `exc_info` is set
                    # and the traceback is what the log line is for.
                    logger.exception("benchmark_worker_failed")  # noqa: LOG004
                    _finish(
                        False,
                        "",
                        "failed",
                        completed_cases,
                        error="The benchmark stopped unexpectedly.",
                    )

        self._active_benchmark_thread = threading.Thread(
            target=_run,
            name="stt_app_local_benchmark",
            daemon=True,
        )
        # `Thread.start()` can raise `RuntimeError` when the interpreter
        # cannot create another thread, and `MemoryError` when it cannot
        # allocate one. The busy marker is already set at that point, and
        # nothing clears it but the completion signal that will never arrive
        # -- so the dialog stays busy for the rest of the session: the control
        # stays disabled and `reload_from_store` is deferred forever, silently.
        try:
            self._active_benchmark_thread.start()
        except _THREAD_START_ERRORS as exc:
            self._active_benchmark_thread = None
            self._benchmark_cancel_event = None
            # A `MemoryError` usually carries no message.
            message = f"Could not start the benchmark: {exception_reason(exc)}"
            self._set_benchmark_status(message, "#b71c1c")
            # The summary view was already primed with the running summary a
            # few lines above, and `setPlainText` puts that straight into the
            # Overview's Status row -- so Details went on reading "running"
            # for a benchmark that never began, contradicting the status line
            # right next to it.
            self.benchmark_results_panel.set_status_text(message)
            # Nothing will run, so nothing is counted; the plan rows stay as
            # the selection's Pending list.
            self._set_benchmark_progress(0, 0)
            self._benchmark_run_started_at = None
            self._stop_benchmark_running_case()
        self._update_benchmark_actions()

    def _on_benchmark_progress(self, text: str) -> None:
        self._set_benchmark_status(text, "#555")
        case_index = _benchmark_progress_case_index(text)
        if case_index is not None:
            self._benchmark_plan_running_index = case_index
            self._benchmark_case_started_at = time.monotonic()
            self._benchmark_plan_phase = _BENCHMARK_PLAN_PHASE_STARTING
            self._benchmark_case_timer.start()
            self._tick_benchmark_running_case()
            # Brought into view once, when it starts: a reader who scrolls
            # away during the case is not pulled back every second.
            item = self.benchmark_plan_table.item(case_index - 1, 0)
            if item is not None:
                self.benchmark_plan_table.scrollToItem(item)
            return
        phase = _benchmark_progress_phase(text)
        if phase is not None and self._benchmark_plan_running_index is not None:
            self._benchmark_plan_phase = phase
            self._tick_benchmark_running_case()

    def _tick_benchmark_running_case(self) -> None:
        """Redraw the running case's Status cell and the caption's times."""
        index = self._benchmark_plan_running_index
        started = self._benchmark_case_started_at
        if index is not None and started is not None:
            self._mark_benchmark_plan_case(
                index,
                _benchmark_running_text(
                    self._benchmark_plan_phase, time.monotonic() - started
                ),
            )
        self._refresh_benchmark_plan_caption()

    def _stop_benchmark_running_case(self) -> None:
        """No case is running: forget it, and stop counting unless a run is.

        Between two cases the run's elapsed time on the caption still counts.
        """
        self._benchmark_plan_running_index = None
        self._benchmark_case_started_at = None
        timer = getattr(self, "_benchmark_case_timer", None)
        if (
            timer is not None
            and getattr(self, "_benchmark_run_started_at", None) is None
        ):
            timer.stop()

    def _on_benchmark_case_finished(self, payload: object) -> None:
        if not isinstance(payload, BenchmarkCase):
            return
        self._current_benchmark_cases.append(payload)
        finished = len(self._current_benchmark_cases)
        # The row is the case the runner announced last, not the nth
        # delivered: a case event the parent could not read is logged and
        # skipped, and counting deliveries then put the next result on the
        # dropped case's row -- Done with another model's numbers, while the
        # model that was measured read Skipped at the end.
        index = self._benchmark_plan_running_index or finished
        self._mark_benchmark_plan_case(
            index,
            _benchmark_plan_done_status(payload),
        )
        self._benchmark_plan_finished_rows.add(index - 1)
        self._stop_benchmark_running_case()
        self._set_benchmark_progress(finished, self.benchmark_plan_table.rowCount())
        self._refresh_benchmark_plan_caption()
        summary = self._benchmark_summary(
            self._current_benchmark_cases,
            status="running",
        )
        self.benchmark_results_panel.show_live(
            summary,
            self._current_benchmark_cases,
        )

    def _on_benchmark_finished(
        self,
        success: bool,
        text: str,
        payload: object,
    ) -> None:
        self._active_benchmark_thread = None
        self._benchmark_cancel_event = None
        # Before the caption is redrawn below: the run is no longer counted.
        self._benchmark_run_started_at = None
        self._update_benchmark_actions()

        status = "failed" if not success else "completed"
        failure_detail = text
        options = self._current_benchmark_options
        raw_cases: object = payload
        if isinstance(payload, dict):
            raw_cases = payload.get("cases", [])
            raw_options = payload.get("options", None)
            if isinstance(raw_options, BenchmarkOptions):
                options = raw_options
            raw_environment = payload.get("environment", None)
            if isinstance(raw_environment, BenchmarkEnvironment):
                self._current_benchmark_environment = raw_environment
            status = str(payload.get("status", status))
            failure_detail = str(payload.get("error", "") or "")

        if not isinstance(raw_cases, (list, tuple)):
            raw_cases = []
        cases = [case for case in raw_cases if isinstance(case, BenchmarkCase)]
        if not success:
            # A failure decides the status whatever the payload claims.
            status = "failed"
        if status == "completed" and any(case.error is not None for case in cases):
            status = "completed_with_errors"
        self._current_benchmark_cases = cases
        self._current_benchmark_options = options
        self._set_benchmark_progress(0, 0)
        self._stop_benchmark_running_case()
        self._skip_unfinished_benchmark_plan_cases()
        history_error = ""

        if cases and options is not None:
            entry = BenchmarkHistoryEntry.new(
                status=status,
                summary=text,
                options=options,
                cases=cases,
                environment=self._current_benchmark_environment,
            )
            self._current_benchmark_entry = entry
            self._last_finished_benchmark_entry = entry
            self.benchmark_results_panel.show_entry(entry)
            try:
                self._benchmark_history_store.add_entry(entry)
            except Exception as exc:
                history_error = exception_reason(exc)
                self._benchmark_shown_entry_unsaved = True
                self._refresh_benchmark_history_list()
            else:
                self._refresh_benchmark_history_list(select_entry=entry)
        else:
            self._current_benchmark_entry = None
            # The list first: with no history its refresh writes the "No
            # benchmark yet" placeholder, which would replace this outcome.
            self._refresh_benchmark_history_list()
            if cases:
                # Cases without the run's options: unreachable from the
                # window, which always passes them; shown, not saved.
                self.benchmark_results_panel.show_cases(cases)
                self.benchmark_results_panel.set_status_text(text)
            else:
                self.benchmark_results_panel.show_without_results(
                    _benchmark_status_text(status),
                    "No case finished. Nothing was saved.",
                    text,
                )

        # After the history write, and only for a run that ran to the end: a
        # cancel stopped somewhere the user chose and a failure somewhere
        # unknown, so neither is a comparison the app may act on by itself.
        # Skipped while shutting down, like every other write this dialog
        # makes from a queued signal -- `shutdown()` delivers those from
        # `aboutToQuit`, with nothing left to run what they start.
        measured_devices_note = ""
        if (
            success
            and status in {"completed", "completed_with_errors"}
            and not self._shutdown_started
        ):
            measured_devices_note = self._apply_measured_onnx_devices(cases)

        if history_error:
            self._set_benchmark_status(
                f"Benchmark finished, but history could not be saved: {history_error}",
                "#b26a00",
            )
        elif not success:
            if cases:
                self._set_benchmark_status(
                    f"The benchmark stopped early: {failure_detail} "
                    "Cases already measured were saved.",
                    "#b26a00",
                )
            else:
                self._set_benchmark_status(failure_detail, "#b71c1c")
        elif status == "canceled":
            if cases:
                self._set_benchmark_status(
                    "Benchmark canceled. Partial results were saved.",
                    "#b26a00",
                )
            else:
                self._set_benchmark_status(
                    "Benchmark canceled before producing results.",
                    "#b26a00",
                )
        elif any(case.error is not None for case in cases):
            self._set_benchmark_status(
                " ".join(
                    part
                    for part in (
                        (
                            "Benchmark completed with errors and was saved to "
                            "history. See the summary for details."
                        ),
                        # A run that failed on one model can still have
                        # compared another on two devices, and that write has
                        # already happened -- so it has to be reported on this
                        # line as much as on the clean one.
                        measured_devices_note,
                    )
                    if part
                ),
                "#b26a00",
            )
        elif not cases:
            # The history arm above skips an empty case list, and this line
            # claimed a save that had not happened. Reachable through this
            # slot alone: the window cannot select no model, and a model the
            # runner refuses yields an error case, not none.
            self._set_benchmark_status(
                "Benchmark finished with no cases. Nothing was saved.",
                "#b26a00",
            )
        else:
            self._set_benchmark_status(
                " ".join(
                    part
                    for part in (
                        "Benchmark finished and saved to history.",
                        measured_devices_note,
                    )
                    if part
                ),
                "#1b5e20",
            )
        self._expand_benchmark_results_area()
        self._update_benchmark_actions()

    def _apply_measured_onnx_devices(self, cases: list[BenchmarkCase]) -> str:
        """Store the device each measured model ran fastest on, and say so.

        The write goes to the store rather than to this dialog's widgets: the
        field has none, and the controller reloads from the file. Order as in
        `_persist_history_limit_now` -- the file first, the signal after it, so
        nothing can act on a device order that never reached disk.

        Returns a sentence for the run's status line, empty when the run
        changed nothing.
        """
        selected = str(self.model_combo.currentData() or "")
        unchanged_note = self._uncomparable_device_note(cases, selected)
        # Asked without the stored map first: which models a run can compare
        # does not depend on it, and a run that compared nothing must not even
        # read the settings file.
        if not measured_fastest_devices(cases):
            return unchanged_note
        try:
            stored = self._load_settings_for_edit()
            current = dict(getattr(stored, "onnx_auto_preferred_devices", {}) or {})
            updates = measured_fastest_devices(cases, current)
            merged = {**current, **updates}
            if merged == current:
                # A confirming run does not rewrite settings or reload a model.
                return unchanged_note
            self._settings_store.save(
                replace(stored, onnx_auto_preferred_devices=merged)
            )
        except Exception as exc:
            logger.warning("Failed to store the measured ONNX device order: %s", exc)
            return f"The measured device order could not be saved: {exc}"
        # Both snapshots, or the next Save reads the write as an edit of its
        # own and undoes it -- the shape `_dialog_edits_over_stored` exists for.
        self._loaded_settings = replace(
            self._loaded_settings, onnx_auto_preferred_devices=merged
        )
        self._populated_settings = replace(
            self._populated_settings, onnx_auto_preferred_devices=merged
        )
        self._update_local_onnx_device_row()
        # A successful write takes effect for the controller's next job.
        self.settings_changed.emit()

        # A stored device that already leads the model's chain reorders
        # nothing, so "now starts with" is said only where the first device
        # really moved -- on this machine the usual outcome is WebGPU measured
        # and WebGPU kept.
        before = {model: auto_first_onnx_device(model, current) for model in updates}
        after = {model: auto_first_onnx_device(model, merged) for model in updates}
        moved = [model for model in updates if before[model] != after[model]]
        parts: list[str] = []
        if selected in updates and current.get(selected) != updates[selected]:
            label = onnx_device_label(after[selected])
            if selected in moved:
                parts.append(f"Auto now starts with {label} for {selected}.")
            else:
                parts.append(
                    f"Auto keeps {label} first for {selected}: nothing measured "
                    "was clearly faster."
                )
        others = [model for model in moved if model != selected]
        if others:
            scope = "other model(s)" if parts else "model(s)"
            parts.append(f"Auto device order updated for {len(others)} {scope}.")
        if unchanged_note:
            parts.append(unchanged_note)
        return " ".join(parts)

    @staticmethod
    def _uncomparable_device_note(cases: list[BenchmarkCase], selected: str) -> str:
        """Why a comparison of the selected model changed nothing, or "".

        The note under ONNX Device tells the user to run a comparison. On a
        machine whose GPU targets all fail, that run measures one device, which
        rightly stores nothing -- and said nothing either. Only for the selected
        model: the line is about the run, not a report on every model in it.
        """
        measured = uncomparable_device_models(cases).get(selected)
        if measured is None:
            return ""
        if not measured:
            return (
                f"Auto's device order for {selected} is unchanged: no device "
                "could be measured."
            )
        return (
            f"Auto's device order for {selected} is unchanged: only "
            f"{onnx_device_label(measured[0])} could be measured."
        )

    def _refresh_benchmark_history_list(
        self,
        *,
        select_entry: BenchmarkHistoryEntry | None = None,
    ) -> None:
        if not hasattr(self, "benchmark_history_list"):
            return
        previous_scroll = self.benchmark_history_list.verticalScrollBar().value()
        # The shown run stays selected across a rebuild, so the list and
        # Results keep naming the same run.
        if select_entry is None:
            select_entry = self._current_benchmark_entry
        self.benchmark_history_list.setRowCount(0)
        selected_row = -1
        for row, entry in enumerate(self._benchmark_history_store.recent_entries(20)):
            self.benchmark_history_list.insertRow(row)
            successful = [
                case for case in entry.cases if case.error is None and case.runs
            ]
            # Over the measured factors only: `min` over a NaN keeps whichever
            # case comes first, so a run whose first case had no numbers read
            # "-" while its second had measured one.
            best_rtf = min(
                (case.avg_rtf for case in successful if math.isfinite(case.avg_rtf)),
                default=float("nan"),
            )
            actual_runs = sum(len(case.runs) for case in entry.cases)
            models_label, models_tooltip = _benchmark_models_label(entry)
            values = {
                _BENCHMARK_HISTORY_RECORDED_COLUMN: _benchmark_created_label(
                    entry.created_at
                ),
                _BENCHMARK_HISTORY_AUDIO_COLUMN: (
                    entry.options.audio_name
                    or Path(entry.options.audio_path).name
                    or "-"
                ),
                _BENCHMARK_HISTORY_RUNS_COLUMN: str(actual_runs),
                _BENCHMARK_HISTORY_BEST_RTF_COLUMN: _format_number(best_rtf),
                _BENCHMARK_HISTORY_STATUS_COLUMN: _benchmark_status_text(entry.status),
                _BENCHMARK_HISTORY_MODELS_COLUMN: models_label,
            }
            for column in range(len(_BENCHMARK_HISTORY_COLUMNS)):
                value = values[column]
                item = QtWidgets.QTableWidgetItem(value)
                item.setToolTip(
                    models_tooltip
                    if column == _BENCHMARK_HISTORY_MODELS_COLUMN
                    else value
                )
                if column == _BENCHMARK_HISTORY_RECORDED_COLUMN:
                    item.setData(QtCore.Qt.UserRole, entry)
                self.benchmark_history_list.setItem(row, column, item)
            if (
                select_entry is not None
                and entry.identity_key() == select_entry.identity_key()
            ):
                selected_row = row
        if selected_row >= 0:
            self.benchmark_history_list.setCurrentRow(selected_row)
        restore_vertical_scrollbar(self.benchmark_history_list, previous_scroll)
        self._update_benchmark_action_row()
        self._show_benchmark_empty_state_if_idle()

    def _selected_benchmark_history_entry(self) -> BenchmarkHistoryEntry | None:
        if not hasattr(self, "benchmark_history_list"):
            return None
        # The selection, not `currentRow()`: a Ctrl+click on the selected
        # row of this SingleSelection table deselects it and leaves it
        # current, and the action row then offered Open in Window and
        # Delete Selected for a row nothing showed as selected.
        selected = self.benchmark_history_list.selectionModel().selectedRows()
        if not selected:
            return None
        item = self.benchmark_history_list.item(
            selected[0].row(), _BENCHMARK_HISTORY_RECORDED_COLUMN
        )
        if item is None:
            return None
        entry = item.data(QtCore.Qt.UserRole)
        return entry if isinstance(entry, BenchmarkHistoryEntry) else None

    def _benchmark_subject_entry(self) -> BenchmarkHistoryEntry | None:
        """The stored run Open in Window and Export act on.

        The run Results shows. A running benchmark owns Results and shows no
        stored run, so then it is the selected History row (the one thing
        Open in Window may still read). With no run running the selected row
        is the shown run, except for a run whose history write failed (shown,
        in no row) and after a Ctrl+click deselect (shown, nothing selected);
        the shown run wins in both.
        """
        if self._current_benchmark_entry is not None:
            return self._current_benchmark_entry
        return self._selected_benchmark_history_entry()

    def _update_benchmark_action_row(self) -> None:
        if not hasattr(self, "clear_benchmark_history_button"):
            return
        busy = self._active_benchmark_thread is not None
        subject = self._benchmark_subject_entry()
        # Not gated on `busy`: opening a stored run in a window of its own
        # reads the entry and nothing else, so it cannot reach the case list
        # a running benchmark is filling.
        self.open_benchmark_results_window_button.setEnabled(subject is not None)
        self.export_benchmark_results_button.setEnabled(
            (not busy) and subject is not None
        )
        # Not during a run: it rewrites the Run window's choices, which the
        # running benchmark's plan was taken from.
        self.run_benchmark_again_button.setEnabled((not busy) and subject is not None)
        for window in self._benchmark_result_windows.values():
            window.run_again_button.setEnabled(not busy)
        self.clear_benchmark_results_button.setEnabled(
            (not busy) and self._benchmark_result_is_shown()
        )
        self.delete_benchmark_history_button.setEnabled(
            (not busy) and self._selected_benchmark_history_entry() is not None
        )
        self.clear_benchmark_history_button.setEnabled(
            (not busy) and self.benchmark_history_list.count() > 0
        )

    def _on_benchmark_history_selection_changed(self) -> None:
        """The selected row is the run Results shows.

        Not during a run, which owns Results (Open in Window still reads the
        row), and not for the run already shown: a finished run selects its
        own new row, and reloading it would replace the finish's status line.
        """
        self._update_benchmark_action_row()
        if self._active_benchmark_thread is not None:
            return
        entry = self._selected_benchmark_history_entry()
        current = self._current_benchmark_entry
        if entry is None or (
            current is not None and current.identity_key() == entry.identity_key()
        ):
            return
        if not self._may_replace_shown_benchmark_result():
            # Keep: the shown run is no row, so the selection before this
            # click was none, and it goes back to that without a reload.
            self._deselect_benchmark_history()
            return
        self._load_benchmark_history_entry(entry)

    def _may_replace_shown_benchmark_result(
        self,
        question: str = "Show the selected run instead and discard the shown one?",
    ) -> bool:
        """Ask before a load replaces a run that only Results still holds.

        A finished run whose history write failed is in no row; a click on
        any row replaced it silently, and only Export could still
        have saved it.
        """
        if not self._benchmark_shown_entry_unsaved:
            return True
        answer = QtWidgets.QMessageBox.question(
            self,
            "Replace unsaved result",
            "The run shown in Results was not saved to Benchmark History; "
            f"Export... is the only way to keep it.\n\n{question}",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        return answer == QtWidgets.QMessageBox.Yes

    def _deselect_benchmark_history(self) -> None:
        """Clear the History selection without loading anything."""
        if not hasattr(self, "benchmark_history_list"):
            return
        table = self.benchmark_history_list
        table.blockSignals(True)
        try:
            table.clearSelection()
        finally:
            table.blockSignals(False)
        self._update_benchmark_action_row()

    def _open_benchmark_history_item_window(
        self,
        item: QtWidgets.QTableWidgetItem,
    ) -> None:
        """A double-click or Enter on a History row: its run in a window.

        Allowed during a run, like Open in Window: the window reads the stored
        entry and never the case list the running benchmark appends to (a
        double-click used to load the row into Results, which a run owns).
        """
        first = self.benchmark_history_list.item(
            item.row(), _BENCHMARK_HISTORY_RECORDED_COLUMN
        )
        entry = first.data(QtCore.Qt.UserRole) if first is not None else None
        if isinstance(entry, BenchmarkHistoryEntry):
            self._open_benchmark_results_window(entry)

    def _load_benchmark_history_entry(self, entry: BenchmarkHistoryEntry) -> None:
        self._benchmark_shown_entry_unsaved = False
        self._current_benchmark_entry = entry
        self._current_benchmark_options = entry.options
        self._current_benchmark_environment = entry.environment
        self._current_benchmark_cases = list(entry.cases)
        self.benchmark_results_panel.show_entry(entry)
        # Cleared rather than "Loaded benchmark history entry.": Results now
        # shows what was selected, and the previous run's or export's line no
        # longer describes it.
        self._set_benchmark_status("", "#555")
        # No `_expand_benchmark_results_area()` here: a load is a selection
        # now, and resetting the splitter on every click or arrow press undid
        # the size the user had dragged it to. Only a run's finish resets it.
        self._update_benchmark_actions()

    def _open_benchmark_subject_window(self) -> None:
        entry = self._benchmark_subject_entry()
        if entry is not None:
            self._open_benchmark_results_window(entry)

    def _open_benchmark_results_window(
        self,
        entry: BenchmarkHistoryEntry,
    ) -> None:
        """Show *entry* in its own window, raising the one it already has."""
        key = entry.identity_key()
        window = self._benchmark_result_windows.get(key)
        if window is None:
            window = BenchmarkResultsWindow(
                entry,
                export_entry=self._export_benchmark_entry,
                run_again=self._run_benchmark_again,
                available_size=self._available_dialog_size(),
                column_layout=self._benchmark_results_column_layout,
                parent=self,
            )
            self._benchmark_result_windows[key] = window
            window.finished.connect(
                lambda _result, key=key: self._forget_benchmark_results_window(key)
            )
            window.run_again_button.setEnabled(self._active_benchmark_thread is None)
        window.show_or_restore()
        window.raise_()
        window.activateWindow()

    def _forget_benchmark_results_window(self, key: tuple[str, str, str]) -> None:
        window = self._benchmark_result_windows.pop(key, None)
        if window is None:
            return
        # Dropped from the registry before the deletion is scheduled, and the
        # registry is the only reference: `deleteLater` destroys the window on
        # the next event-loop pass, so nothing can read a dead wrapper. Hiding
        # (with the settings dialog) emits no `finished` and keeps the window.
        window.deleteLater()

    def _close_benchmark_results_window(self, key: tuple[str, str, str]) -> None:
        window = self._benchmark_result_windows.get(key)
        if window is None:
            return
        # `QDialog.close()` runs `reject()` -- and so emits `finished` -- only
        # while the window is visible. A pop-out hidden with the settings
        # dialog closes silently, which left its key and the window in the
        # registry for the life of the app. The entry is dropped here either
        # way; for a visible window `finished` has already done it, and
        # `_forget_benchmark_results_window` is a no-op the second time.
        window.close()
        self._forget_benchmark_results_window(key)

    def _close_all_benchmark_results_windows(self) -> None:
        # Over a copy: closing removes the key.
        for key in list(self._benchmark_result_windows):
            self._close_benchmark_results_window(key)

    def _export_benchmark_subject(self) -> None:
        entry = self._benchmark_subject_entry()
        if entry is not None:
            self._export_benchmark_entry(entry)

    def _export_benchmark_entry(self, entry: BenchmarkHistoryEntry) -> None:
        suggested = (
            Path.home()
            / "Documents"
            / f"benchmark_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"  # noqa: DTZ005 (local time names a file the user saves)
        )
        path, selected_filter = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export benchmark results",
            str(suggested),
            "CSV files (*.csv);;Excel workbooks (*.xlsx);;Markdown files (*.md)",
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return
        output_path = Path(path)
        if output_path.suffix.lower() not in {".csv", ".xlsx", ".md", ".markdown"}:
            if "xlsx" in selected_filter.lower():
                suffix = ".xlsx"
            elif (
                "markdown" in selected_filter.lower()
                or "*.md" in selected_filter.lower()
            ):
                suffix = ".md"
            else:
                suffix = ".csv"
            output_path = output_path.with_suffix(suffix)
        try:
            # The picker returns a name, without whether it confirmed an overwrite.
            # Ask here once for the destination after applying the format suffix.
            confirmed_stamp = _export_destination_stamp(output_path)
            if confirmed_stamp is not None:
                answer = QtWidgets.QMessageBox.question(
                    self,
                    "Replace existing benchmark export?",
                    f"The export will be written to:\n{output_path}\n\nReplace this file?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.No,
                )
                if answer != QtWidgets.QMessageBox.Yes:
                    return

            def publish(staged: Path, destination: Path) -> None:
                if confirmed_stamp is not None:
                    current_stamp = _export_destination_stamp(destination)
                    if current_stamp == confirmed_stamp:
                        staged.replace(destination)
                        return
                    if current_stamp is not None:
                        raise OSError(
                            f"The destination changed while exporting: {destination}. "
                            "Choose Export again to save."
                        )
                try:
                    publish_new_file(staged, destination)
                except FileExistsError as exc:
                    raise OSError(
                        f"A file appeared at the destination: {destination}. "
                        "Choose Export again to save."
                    ) from exc

            export_benchmark_entry(output_path, entry, publish=publish)
        except Exception as exc:
            # The status line as well: it went on naming the previous
            # export's file after the user had dismissed this failure.
            self._set_benchmark_status(f"Export failed: {exc}", "#b71c1c")
            QtWidgets.QMessageBox.warning(
                self,
                "Export failed",
                f"Failed to export benchmark results: {exc}",
            )
            return
        self._set_benchmark_status(
            f"Benchmark exported to {output_path}.",
            "#1b5e20",
        )

    def _delete_selected_benchmark_history(self) -> None:
        entry = self._selected_benchmark_history_entry()
        if entry is None:
            return
        answer = QtWidgets.QMessageBox.question(
            self,
            "Delete benchmark entry",
            "Delete the selected benchmark result from history?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return
        try:
            removed = self._benchmark_history_store.delete_entry(entry)
        except Exception as exc:
            # A store that could not read its file refuses to write it
            # (`persistence.StoreUnavailableError`); the rows on screen came
            # from an earlier load, so the action is reachable while another
            # program holds the file. Reported on the status line this tab
            # already reports a not-found entry on.
            self._set_benchmark_status(str(exc), "#b71c1c")
            return
        if removed <= 0:
            # The store re-read the file for the delete and found no such
            # entry -- hand-edited, or damaged by another program while
            # Settings was open and quarantined on that read. The list shows
            # what the store holds now, not the rows of before.
            self._refresh_benchmark_history_list()
            self._update_benchmark_actions()
            self._set_benchmark_status(
                "Selected benchmark entry was not found.", "#b71c1c"
            )
            return
        # The entry is gone, so a window still showing it would outlive the run
        # it was opened for and could never be reopened from History.
        self._close_benchmark_results_window(entry.identity_key())
        if (
            self._current_benchmark_entry is not None
            and self._current_benchmark_entry.identity_key() == entry.identity_key()
        ):
            # Off the Results too: it stayed there with Export and Open in
            # Window disabled, a run that no longer existed.
            self._clear_benchmark_results()
        self._refresh_benchmark_history_list()

    def _clear_benchmark_history(self) -> None:
        if self._benchmark_history_store.count() <= 0:
            # Nothing to clear as the store reads the file now; the table may
            # still show the rows of a file quarantined on that read.
            self._refresh_benchmark_history_list()
            self._update_benchmark_actions()
            return
        answer = QtWidgets.QMessageBox.question(
            self,
            "Clear benchmark history",
            "Delete all stored benchmark results?"
            + (
                # It is in no row, so the clear takes it off Results too.
                "\n\nThe run shown in Results was not saved to history and "
                "is discarded as well."
                if self._benchmark_shown_entry_unsaved
                else ""
            ),
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return
        try:
            self._benchmark_history_store.clear()
        except Exception as exc:
            # The count above answers 0 for a store with no readable copy, so
            # this used to be out of reach -- but a locked primary beside a
            # readable backup answers the backup's count, and the clear is
            # then reached and refused.
            self._set_benchmark_status(str(exc), "#b71c1c")
            return
        self._close_all_benchmark_results_windows()
        self._clear_benchmark_results()
        self._refresh_benchmark_history_list()
        self._update_benchmark_actions()
