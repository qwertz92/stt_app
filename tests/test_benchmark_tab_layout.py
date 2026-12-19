"""Benchmark tab geometry: what fits on a small screen, what is cut off."""

from __future__ import annotations

import pytest
from PySide6 import QtCore, QtTest, QtWidgets
from test_benchmark_results_ux import _dialog, _measured_case, _settle_table
from test_settings_dialog_general_ux import _AppFont

from stt_app.benchmark_history import (
    BenchmarkHistoryEntry,
    BenchmarkHistoryStore,
    BenchmarkOptions,
)
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_dialog_helpers import (
    _DEFAULT_SETTINGS_DIALOG_SIZE,
    compact_table_row_height,
)

# A 1366x768 screen at 100% with a 40 px taskbar leaves 728 px, and the dialog
# keeps a 48 px screen margin (`_DIALOG_SCREEN_MARGIN`), so it opens at most
# 680 px tall there.
_SMALL_SCREEN_DIALOG_HEIGHT = 680


def _shown_benchmark_tab():
    dialog, app = _dialog()
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    QtTest.QTest.qWait(50)
    app.processEvents()
    return dialog, app


def _bottom_in(page: QtWidgets.QWidget, widget: QtWidgets.QWidget) -> int:
    return widget.mapTo(page, QtCore.QPoint(0, widget.height())).y()


def test_the_benchmark_tab_fits_a_dialog_on_a_small_screen():
    """The page asked for 675 px, which is 806 px of dialog: on a 680 px
    dialog the Results action row (Clear Loaded, Open in Window, Export
    Loaded) lay entirely below the visible page, and on 700 px the details
    view overlapped it by 9 px."""
    dialog, app = _shown_benchmark_tab()
    page = dialog.tabs.widget(dialog._benchmark_tab_index)
    content_height = page.widget().minimumSizeHint().height()
    chrome = dialog.height() - page.height()
    point_size = app.font().pointSizeF()
    if point_size != 9.0:
        dialog.hide()
        pytest.skip(
            f"the {_SMALL_SCREEN_DIALOG_HEIGHT} px budget is a 9 pt number; this "
            f"session runs at {point_size} pt and the page needs "
            f"{content_height} px plus {chrome} px around it"
        )

    assert content_height + chrome <= _SMALL_SCREEN_DIALOG_HEIGHT

    dialog.resize(dialog.width(), _SMALL_SCREEN_DIALOG_HEIGHT)
    QtTest.QTest.qWait(50)
    app.processEvents()

    # Fits without scrolling: the page needs less than the dialog gives it.
    assert page.verticalScrollBar().isVisible() is False
    for button in _action_buttons(dialog):
        assert _bottom_in(page, button) <= page.height(), button.text()
    details_bottom = _bottom_in(page, dialog.benchmark_summary_text)
    actions_top = dialog.clear_benchmark_results_button.mapTo(page, QtCore.QPoint()).y()
    assert details_bottom <= actions_top
    dialog.hide()


_LONG_MODEL_IDS = (
    "granite-5.0-470m-turboctc-multi",
    "cohere-transcribe-03-2026",
    "parakeet-tdt-0.6b-v3",
)


def _model_column_need(table: QtWidgets.QTableWidget, text: str) -> int:
    # The item's text plus the cell's own margins on both sides.
    margin = table.style().pixelMetric(QtWidgets.QStyle.PM_FocusFrameHMargin) + 1
    return table.fontMetrics().horizontalAdvance(text) + 2 * margin


def test_the_results_table_shows_long_model_names_whole_at_the_default_width():
    """Every column was 100 px wide except the last, Status, which took all
    the room left: "OK" sat in a 190 px cell while
    "granite-5.0-470m-turboctc-multi" (183 px of text) was cut to 100 px in
    the Model column. At the default 860 px the Model column now holds it
    whole (191 px); at the 801 px minimum it gets 185 px and the cell's
    tooltip carries the name."""
    dialog, app = _shown_benchmark_tab()
    if app.font().pointSizeF() != 9.0:
        dialog.hide()
        pytest.skip("the 860 px width was measured against 9 pt text")
    dialog.resize(_DEFAULT_SETTINGS_DIALOG_SIZE.width(), dialog.height())
    table = dialog.benchmark_results_table
    dialog.benchmark_results_panel.show_cases(
        [_measured_case(model, 0.05) for model in _LONG_MODEL_IDS]
    )
    _settle_table(app, table)

    width = table.columnWidth(1)
    for row, model in enumerate(_LONG_MODEL_IDS):
        assert width >= _model_column_need(table, model), (model, width)
        assert table.item(row, 1).toolTip() == model
    dialog.hide()


def _resolved_case(model, rtf, *, requested, device, requested_compute, compute):
    case = _measured_case(model, rtf, device=device)
    case.requested_device = requested
    case.compute_type = compute
    case.requested_compute_type = requested_compute
    return case


@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_a_live_case_moves_no_results_column(point_size: float):
    """The short columns size to their header, which is wider than any value
    they hold, so a case finishing mid-run cannot shift the columns. Cases
    carry what was asked for and what ran: shown as "auto -> webgpu" and
    "int8 -> int8_float32", the Device and Compute columns widened as each
    case arrived and the Model column fell from 228 to 195 px at 11.25 pt,
    cutting a 222 px model name.

    The Model column is content-sized since the columns became the user's
    (it no longer stretches), so the run reserves its planned models' names
    when it starts: a name arriving later is then never wider. A stretched
    column at the minimum width was 250 px at 13.5 pt where the longest name
    needs 265, so it is also checked whole here."""
    with _AppFont(point_size) as app:
        dialog, _ = _dialog()
        dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
        dialog.show()
        QtTest.QTest.qWait(50)
        app.processEvents()
        dialog.resize(dialog.minimumWidth(), dialog.height())
        QtTest.QTest.qWait(50)
        table = dialog.benchmark_results_table
        header = table.horizontalHeader()
        panel = dialog.benchmark_results_panel

        def sizes() -> list[int]:
            return [header.sectionSize(c) for c in range(table.columnCount())]

        planned = ["large-v3-turbo", "cohere-transcribe-03-2026", "large-v3"]
        planned.append(_LONG_MODEL_IDS[0])
        panel.begin_run("Running", planned)
        _settle_table(app, table)
        empty = sizes()
        for model in planned:
            need = _model_column_need(table, model)
            assert empty[1] >= need, (point_size, model, empty[1], need)
        whisper = _resolved_case(
            "large-v3-turbo",
            0.05,
            requested="auto",
            device="cpu",
            requested_compute="int8",
            compute="int8_float32",
        )
        panel.show_cases([whisper])
        _settle_table(app, table)
        first = sizes()
        cohere = _resolved_case(
            "cohere-transcribe-03-2026",
            99.0,
            requested="auto",
            device="webgpu",
            requested_compute="onnx-q4",
            compute="onnx-q4",
        )
        slow = _resolved_case(
            "large-v3",
            99.0,
            requested="webgpu",
            device="cpu",
            requested_compute="float16",
            compute="float32",
        )
        panel.show_cases([whisper, cohere, slow])
        _settle_table(app, table)

        assert first == empty, (point_size, empty, first)
        assert sizes() == empty, (point_size, empty, sizes())
        dialog.hide()


def _skip_when_the_screen_caps_the_action_row(dialog, page) -> None:
    """Skip, with the measured widths, on a screen narrower than the action row.

    The screen caps the dialog's minimum width (`_available_dialog_size`).
    Since the row holds seven buttons (Compare, 2026-12-08) the page needs
    966 px at 13.5 pt, and the CI runner's 976 px dialog leaves it 950: the
    row's end is cut there (`docs/agents/known-limitations.md`, found by the
    release dry run for v0.17.0). A dialog the screen does not cap runs every
    assertion, so a row that outgrows its own minimum width still fails.
    """
    needed = page.widget().minimumSizeHint().width()
    room = page.viewport().width()
    capped = dialog.minimumWidth() == dialog._available_dialog_size().width()
    if capped and needed > room:
        dialog.hide()
        pytest.skip(
            f"the screen caps the dialog at {dialog.width()} px: the Benchmark "
            f"page needs {needed} px and has {room}"
        )


def _action_buttons(dialog) -> list[QtWidgets.QPushButton]:
    return [
        dialog.open_benchmark_results_window_button,
        dialog.export_benchmark_results_button,
        dialog.clear_benchmark_results_button,
        dialog.delete_benchmark_history_button,
        dialog.clear_benchmark_history_button,
    ]


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_action_row_fits_the_minimum_width_and_its_buttons_keep_their_width(
    point_size: float,
):
    """One row holds the five actions that two rows held. At the dialog's
    minimum width no caption may be cut, the row must stay inside the page,
    and a button changing state (enabled, disabled, a run shown or active)
    must not change its width or position."""
    with _AppFont(point_size) as app:
        dialog, _ = _dialog()
        dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
        dialog.show()
        QtTest.QTest.qWait(50)
        app.processEvents()
        dialog.resize(dialog.minimumWidth(), dialog.height())
        QtTest.QTest.qWait(50)
        app.processEvents()
        page = dialog.tabs.widget(dialog._benchmark_tab_index)
        buttons = _action_buttons(dialog)
        _skip_when_the_screen_caps_the_action_row(dialog, page)

        def geometry() -> list[tuple[int, int, int]]:
            return [
                (b.mapTo(page, QtCore.QPoint()).x(), b.width(), b.height())
                for b in buttons
            ]

        idle = geometry()
        for button in buttons:
            assert button.width() >= button.sizeHint().width(), button.text()
        assert idle[-1][0] + idle[-1][1] <= page.width()
        assert [x for x, _w, _h in idle] == sorted(x for x, _w, _h in idle)

        dialog.benchmark_results_panel.show_cases(
            [_measured_case("large-v3-turbo", 0.05)]
        )
        dialog._current_benchmark_cases = [_measured_case("large-v3-turbo", 0.05)]
        dialog._update_benchmark_action_row()
        shown = geometry()
        dialog._active_benchmark_thread = object()
        dialog._update_benchmark_action_row()
        running = geometry()
        dialog._active_benchmark_thread = None
        dialog.hide()

    assert idle == shown == running


def test_the_action_row_sits_under_the_splitter_not_inside_a_box():
    """Dragging the History/Results splitter must not move the row, and the
    two boxes carry no buttons of their own."""
    dialog, app = _shown_benchmark_tab()
    page = dialog.tabs.widget(dialog._benchmark_tab_index)
    splitter = dialog.benchmark_main_splitter
    before = _action_buttons(dialog)[0].mapTo(page, QtCore.QPoint()).y()
    assert _bottom_in(page, splitter) <= before

    splitter.setSizes([splitter.height() // 3, 2 * splitter.height() // 3])
    QtTest.QTest.qWait(50)
    app.processEvents()

    assert _action_buttons(dialog)[0].mapTo(page, QtCore.QPoint()).y() == before
    for box_widget in (dialog.benchmark_history_list, dialog.benchmark_results_table):
        box = box_widget.parentWidget()
        while not isinstance(box, QtWidgets.QGroupBox):
            box = box.parentWidget()
        assert box.findChildren(QtWidgets.QPushButton) == []
    dialog.hide()


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_a_short_dialog_scrolls_the_benchmark_tab_instead_of_squeezing_it(
    point_size: float,
):
    """The tab squeezed its tables down to their minimums and then clipped the
    action row for any dialog shorter than the page's minimum height (673 px at
    9 pt). It is a scroll area now: from that height down the page keeps the
    minimums, the vertical bar appears and reaches the row, and there is never
    a horizontal bar, at the narrowest dialog too. Above it nothing scrolls."""
    with _AppFont(point_size) as app:
        dialog, _ = _dialog()
        dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
        dialog.show()
        QtTest.QTest.qWait(50)
        app.processEvents()
        page = dialog.tabs.widget(dialog._benchmark_tab_index)
        assert isinstance(page, QtWidgets.QScrollArea)
        assert page.horizontalScrollBarPolicy() == QtCore.Qt.ScrollBarAlwaysOff
        # With every tab a scroll area the minimum width must still be the
        # wider of the tab bar and the widest page, and no more: the pane frame
        # was once read as 61 px (the bar's hint minus the stack's) instead of
        # the 6 it is, and the dialog got 55 px wider. At 9 and 11.25 pt the
        # Providers page is the wider one since its region pickers share a row
        # with the key field (2026-11-26); at 13.5 pt it is the tab bar.
        # The screen caps it: the 1024 px CI runner fits 976 px at 13.5 pt,
        # where the tab bar asks for 1026 (release v0.12.0 build, 2026-10-10).
        tabs = dialog.tabs
        frame = tabs.width() - tabs.currentWidget().parentWidget().width()
        margins = dialog.layout().contentsMargins()
        widest_page = max(
            area.widget().minimumSizeHint().width()
            + area.verticalScrollBar().sizeHint().width()
            + 2 * area.frameWidth()
            for area in (tabs.widget(index) for index in range(tabs.count()))
            if isinstance(area, QtWidgets.QScrollArea)
        )
        assert dialog.minimumWidth() == min(
            max(tabs.tabBar().sizeHint().width(), widest_page)
            + frame
            + margins.left()
            + margins.right(),
            dialog._available_dialog_size().width(),
        )
        _skip_when_the_screen_caps_the_action_row(dialog, page)
        content = page.widget()
        needed = content.minimumSizeHint().height()
        chrome = dialog.height() - page.viewport().height()
        results = dialog.benchmark_results_table
        row = dialog.open_benchmark_results_window_button

        def settle(height: int) -> None:
            dialog.resize(dialog.minimumWidth(), height)
            QtTest.QTest.qWait(50)
            app.processEvents()

        settle(needed + chrome + 40)
        roomy = page.verticalScrollBar().isVisible()
        settle(needed + chrome - 40)
        short_heights = (
            dialog.benchmark_history_list.height(),
            results.height(),
            dialog.benchmark_summary_text.height(),
        )
        short_bar = page.verticalScrollBar().isVisible()
        settle(dialog.minimumHeight())
        shortest = page.verticalScrollBar().maximum()
        horizontal = (
            page.horizontalScrollBar().isVisible(),
            page.horizontalScrollBar().maximum(),
        )
        page.verticalScrollBar().setValue(page.verticalScrollBar().maximum())
        app.processEvents()
        row_bottom = row.mapTo(page.viewport(), QtCore.QPoint(0, row.height())).y()
        row_right = max(
            button.mapTo(page.viewport(), QtCore.QPoint(button.width(), 0)).x()
            for button in _action_buttons(dialog)
        )
        viewport = page.viewport().size()
        dialog.hide()

    assert roomy is False
    assert short_bar is True
    assert short_heights[0] >= dialog.benchmark_history_list.minimumHeight()
    assert short_heights[2] >= 120
    assert shortest > 0
    assert horizontal == (False, 0)
    assert row_bottom <= viewport.height()
    assert row_right <= viewport.width()


def _run_over(models: list[str], *, status: str, day: int, selected=None):
    """A stored run that measured *models*; *selected* is what it started with."""
    entry = BenchmarkHistoryEntry.new(
        status=status,
        summary=f"run on day {day}",
        options=BenchmarkOptions(
            audio_path="C:/sample.wav",
            audio_name="sample.wav",
            model_names=list(selected if selected is not None else models),
            device="auto",
            compute_type="int8",
            webgpu_devices=["auto"],
            runs=1,
            beam_size=5,
            language="auto",
            vad_filter=False,
            warmup=True,
            threads=0,
        ),
        cases=[_measured_case(model, 0.05) for model in models],
    )
    entry.created_at = f"2026-10-{day:02d}T10:00:00+00:00"
    return entry


_TWELVE_MODELS = [
    "large-v3-turbo",
    "distil-large-v3.5",
    "small",
    "large-v3",
    "fluid-speech-pro",
    "granite-speech-5.0-2b",
    "nemotron-3.5-asr-streaming-0.6b-int4",
    "parakeet-tdt-0.6b-v3",
    "cohere-transcribe-03-2026",
    "granite-5.0-470m-turboctc-multi",
    "nemotron-3.5-asr-0.6b",
    "medium",
]


def test_the_history_models_cell_counts_the_models_the_run_measured(tmp_path):
    """The column listed `options.model_names` whole (1006 px of text for
    twelve models, cut at 189 px with nothing to say how many there were), and
    a canceled run named the models it never reached. The cell now leads with
    the count of models that have a stored case; the tooltip lists them."""
    canceled = _run_over(
        ["large-v3-turbo", "distil-large-v3.5"],
        status="canceled",
        day=3,
        selected=["large-v3-turbo", "distil-large-v3.5", "small", "large-v3"],
    )
    one = _run_over(["large-v3-turbo"], status="completed", day=2)
    twelve = _run_over(_TWELVE_MODELS, status="completed", day=1)
    dialog, app = _dialog()
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    for entry in (twelve, one, canceled):
        dialog._benchmark_history_store.add_entry(entry)
    dialog._refresh_benchmark_history_list()
    table = dialog.benchmark_history_list

    assert table.item(0, 5).text() == "2 models: large-v3-turbo, distil-large-v3.5"
    assert table.item(1, 5).text() == "1 model: large-v3-turbo"
    assert table.item(2, 5).text() == "12 models: " + ", ".join(_TWELVE_MODELS)
    assert table.item(2, 5).toolTip() == "12 models:\n" + "\n".join(_TWELVE_MODELS)
    assert table.textElideMode() == QtCore.Qt.ElideRight
    _ = app


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_no_history_column_changes_width_when_rows_arrive(point_size: float, tmp_path):
    """Recorded, Runs, Best RTF and Status were sized to their contents, so
    the first "Completed with errors" took 59 px from the Audio and Models
    columns (9 pt) and the next date, 20 px more. The vertical bar that comes
    with the row that outgrew the list takes its 12 px from Models alone, the
    last column. Measured at the dialog's minimum width with five very
    different runs and then 20 rows."""
    with _AppFont(point_size) as app:
        dialog, _ = _dialog()
        dialog._benchmark_history_store = BenchmarkHistoryStore(
            path=tmp_path / "benchmark_history.json"
        )
        dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
        dialog.show()
        QtTest.QTest.qWait(50)
        app.processEvents()
        dialog.resize(dialog.minimumWidth(), 760)
        QtTest.QTest.qWait(50)
        app.processEvents()
        table = dialog.benchmark_history_list
        header = table.horizontalHeader()

        def widths() -> list[int]:
            QtTest.QTest.qWait(30)
            app.processEvents()
            return [header.sectionSize(c) for c in range(table.columnCount())]

        empty = widths()
        seen = [empty]
        for day, (status, models) in enumerate(
            (
                ("completed", ["large-v3-turbo"]),
                ("completed", _TWELVE_MODELS[:3]),
                ("completed_with_errors", _TWELVE_MODELS),
                ("canceled", _TWELVE_MODELS[:2]),
                ("failed", _TWELVE_MODELS),
            ),
            start=1,
        ):
            dialog._benchmark_history_store.add_entry(
                _run_over(models, status=status, day=day)
            )
            dialog._refresh_benchmark_history_list()
            seen.append(widths())
        for day in range(6, 26):
            dialog._benchmark_history_store.add_entry(
                _run_over(["large-v3-turbo"], status="completed", day=day)
            )
        dialog._refresh_benchmark_history_list()
        seen.append(widths())
        metrics = table.fontMetrics()
        margin = 2 * (
            table.style().pixelMetric(QtWidgets.QStyle.PM_FocusFrameHMargin) + 1
        )
        status_need = metrics.horizontalAdvance("Completed with errors") + margin
        recorded_need = metrics.horizontalAdvance("2026-10-30 23:59") + margin
        header_needs = [
            header.sectionSizeFromContents(c).width()
            for c in range(table.columnCount())
        ]
        bar_width = table.verticalScrollBar().sizeHint().width()
        dialog.hide()

    # Models, the last column, is the one stretching column: the bar that comes
    # with the row that outgrew the list takes its own width from it and from
    # nothing else.
    assert all(sizes[:-1] == empty[:-1] for sizes in seen), seen
    assert all(empty[-1] - sizes[-1] in (0, bar_width) for sizes in seen), seen
    assert empty[4] >= status_need
    assert empty[0] >= recorded_need
    for column in (0, 2, 3, 4):
        assert empty[column] >= header_needs[column], column


@pytest.mark.pixel_exact
@pytest.mark.parametrize(
    ("point_size", "compact"),
    [(9.0, False), (11.25, False), (13.5, False), (13.5, True)],
)
def test_the_pinned_history_columns_show_every_value_whole(
    point_size: float, compact: bool, tmp_path, monkeypatch
):
    """The pinned widths were the text plus the item's two margins, one pixel
    short: a table's grid line takes a pixel of every column, so the date lost
    its time ("2026-10-06 ...") and "Completed with errors" its last words in
    every row. The delegate's own answer for a column
    (`sizeHintForColumn`, which counts the margins and the grid line) must fit
    the width the column was pinned to, for the longest status and a date."""
    # This geometry check does not need a subprocess to scan the model cache.
    monkeypatch.setattr("stt_app.settings_dialog._scan_cached_models", lambda _: [])
    width, height = (976, 720) if compact else (1000, 900)
    if compact:
        # A large desktop otherwise lets the dialog's minimum grow with the font.
        monkeypatch.setattr(
            SettingsDialog,
            "_available_dialog_size",
            lambda self: QtCore.QSize(width, height),
        )
    with _AppFont(point_size) as app:
        dialog = _history_dialog_with_runs(tmp_path, app, width=width, height=height)
        if compact:
            assert dialog.width() == width
        table = dialog.benchmark_history_list
        for day, status in enumerate(
            ("completed", "completed_with_errors", "canceled", "failed"), start=1
        ):
            dialog._benchmark_history_store.add_entry(
                _run_over(["large-v3-turbo"], status=status, day=day)
            )
        dialog._refresh_benchmark_history_list()
        _settle_table(app, table)
        header = table.horizontalHeader()
        needed = {
            table.horizontalHeaderItem(c).text(): table.sizeHintForColumn(c)
            for c in range(table.columnCount())
        }
        given = {
            table.horizontalHeaderItem(c).text(): header.sectionSize(c)
            for c in range(table.columnCount())
        }
        dialog.hide()

    short = {
        name: (needed[name], given[name])
        for name in needed
        if needed[name] > given[name]
    }
    assert not short, f"(needed, given) px of the columns that elide: {short}"


def _history_dialog_with_runs(tmp_path, app, *, width: int, height: int):
    """The Benchmark tab, shown, over an empty history store of its own."""
    dialog, _ = _dialog()
    dialog._benchmark_history_store = BenchmarkHistoryStore(
        path=tmp_path / "benchmark_history.json"
    )
    dialog.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
    dialog.tabs.setCurrentIndex(dialog._benchmark_tab_index)
    dialog.show()
    QtTest.QTest.qWait(50)
    app.processEvents()
    dialog.resize(width, height)
    QtTest.QTest.qWait(50)
    app.processEvents()
    return dialog


def _show_runs(dialog, app, count: int) -> None:
    """Make the History hold exactly *count* runs and let the view settle."""
    store = dialog._benchmark_history_store
    store.clear()
    for day in range(count):
        store.add_entry(
            _run_over(["large-v3-turbo"], status="completed", day=1 + day % 28)
        )
    dialog._refresh_benchmark_history_list()
    _settle_table(app, dialog.benchmark_history_list)


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_history_scrollbar_exists_only_while_rows_overflow(
    point_size: float, tmp_path
):
    """Owner: the first field of the Benchmark tab "has a scrolling bar that
    never disappears". It was `AlwaysOn` (a disabled bar beside an empty or
    short list) so that its arrival could not narrow a column. The columns now
    keep still without it (the test below), so it shows when, and only when,
    the rows do not fit."""
    with _AppFont(point_size) as app:
        dialog = _history_dialog_with_runs(tmp_path, app, width=1000, height=900)
        table = dialog.benchmark_history_list
        bar = table.verticalScrollBar()
        row = compact_table_row_height(table)
        viewport_height = table.viewport().height()
        capacity = viewport_height // row
        if capacity < 2:
            # The CI runner's ~749 px screen caps the 900 px dialog
            # (docs/agents/testing.md): at 13.5 pt the History table then holds
            # fewer than two rows, too few to tell "fits" from "overflows".
            dialog.hide()
            pytest.skip(
                f"the History viewport is {viewport_height} px on this screen, "
                f"room for {capacity} rows of {row} px; two are needed"
            )
        seen = []
        for count in (0, capacity, capacity + 1, 0):
            _show_runs(dialog, app, count)
            seen.append((bar.isVisible(), bar.maximum() > 0))
        dialog.hide()

    assert seen == [(False, False), (False, False), (True, True), (False, False)]


@pytest.mark.pixel_exact
def test_six_runs_need_no_scrollbar_in_a_default_size_dialog(tmp_path):
    """The owner has six stored runs. The table used the style's 30 px rows
    where the Results and plan tables use 20 px ones, so six rows needed 180 px
    of a 147 px viewport in the 860x960 dialog (a 33 px range under a bar that
    was always there anyway); at the shared row height they fit with room for a
    seventh."""
    with _AppFont(9.0) as app:
        dialog = _history_dialog_with_runs(
            tmp_path,
            app,
            width=_DEFAULT_SETTINGS_DIALOG_SIZE.width(),
            height=_DEFAULT_SETTINGS_DIALOG_SIZE.height(),
        )
        if dialog.height() < _DEFAULT_SETTINGS_DIALOG_SIZE.height():
            # The claim is about the default-size dialog; the CI runner's
            # ~749 px screen cannot show it (docs/agents/testing.md).
            measured = dialog.height()
            dialog.hide()
            pytest.skip(
                f"the screen fits a {measured} px dialog, not the default "
                f"{_DEFAULT_SETTINGS_DIALOG_SIZE.height()} px one"
            )
        table = dialog.benchmark_history_list
        _show_runs(dialog, app, 7)
        seven = (table.verticalScrollBar().isVisible(), table.rowHeight(0))
        _show_runs(dialog, app, 6)
        six = table.verticalScrollBar().isVisible()
        shared_row_height = compact_table_row_height(dialog.benchmark_results_table)
        dialog.hide()

    assert six is False
    assert seven == (False, shared_row_height)


@pytest.mark.pixel_exact
@pytest.mark.parametrize("point_size", [9.0, 11.25, 13.5])
def test_the_bar_arriving_moves_no_history_column_but_models(
    point_size: float, tmp_path
):
    """With the bar as needed, its 12 px come out of the viewport. Models is
    the last column and the only stretching one, so the five before it keep
    their place and width: with Models in the middle (as it was) the three
    columns to its right moved left by the bar's width when the row that
    outgrew the list arrived."""
    with _AppFont(point_size) as app:
        dialog = _history_dialog_with_runs(tmp_path, app, width=1000, height=900)
        table = dialog.benchmark_history_list
        header = table.horizontalHeader()
        bar = table.verticalScrollBar()
        capacity = table.viewport().height() // compact_table_row_height(table)

        def columns() -> list[tuple[int, int]]:
            return [
                (header.sectionViewportPosition(c), header.sectionSize(c))
                for c in range(table.columnCount())
            ]

        _show_runs(dialog, app, capacity)
        without_bar = columns()
        assert not bar.isVisible()
        _show_runs(dialog, app, capacity + 1)
        assert bar.isVisible()
        with_bar = columns()
        bar_width = bar.width()
        last_title = table.horizontalHeaderItem(table.columnCount() - 1).text()
        dialog.hide()

    assert last_title == "Models"
    assert with_bar[:-1] == without_bar[:-1]
    assert with_bar[-1][0] == without_bar[-1][0]
    assert without_bar[-1][1] - with_bar[-1][1] == bar_width
