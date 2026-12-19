"""Shared widgets, constants and pure helpers for the settings dialog."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass

from PySide6 import QtCore, QtGui, QtWidgets

from . import local_runtime_support
from .benchmark_history import BenchmarkHistoryEntry
from .clipboard_copy import copy_text
from .config import (
    ASSEMBLYAI_REGION_AUTO,
    ASSEMBLYAI_REGION_EU,
    ASSEMBLYAI_REGION_US,
    DEEPGRAM_REGION_EU,
    DEEPGRAM_REGION_GLOBAL,
    DEFAULT_CONCURRENT_TRANSCRIPTION_MODE,
    DEFAULT_ENGINE,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_IMMEDIATE_BACKGROUND_INSERT,
    DEFAULT_MODE,
    DEFAULT_REMOTE_MODELS,
    ENGINE_LABELS,
    GRANITE_CTC_MODEL_SIZE,
    LOCAL_ONNX_MODEL_PRECISION,
    MODEL_ESTIMATED_SIZE_MB,
    NEVER_DOWNLOAD_LABEL,
    REMOTE_MODEL_ROSTERS,
    TRAY_MESSAGE_MAX_CHARS,
    VALID_MODEL_SIZES,
    is_typed_remote_model,
    offered_listed_model,
    retired_remote_successor,
    streaming_engines_phrase,
    streaming_is_experimental,
)
from .local_benchmark import _format_seconds
from .local_benchmark import exception_reason as exception_reason
from .settings_store import (
    _REMOTE_MODEL_FIELDS,
    LISTED_MODEL_ENGINES,
    is_mode_move,
    remote_move_line,
)

# What `Thread.start()` raises when the worker cannot be created: the OS refuses
# the thread (`RuntimeError`) or the interpreter cannot allocate its
# bookkeeping (`MemoryError`). Every worker start in the dialog guards both,
# or its busy marker stays set for the life of the dialog.
_THREAD_START_ERRORS = (RuntimeError, MemoryError)


def _emit_background_signal(
    owner: QtCore.QObject,
    signal_name: str,
    *args: object,
) -> bool:
    try:
        getattr(owner, signal_name).emit(*args)
    except RuntimeError:
        return False
    return True


class MinimumHeightHintListWidget(QtWidgets.QListWidget):
    """A list whose preferred height is its minimum height.

    A settings page is a `QScrollArea` whose content never gets less height
    than its layout's preferred one (wrapped labels make the layout
    height-for-width, and the area then uses the preferred, not the minimum,
    height). A list that prefers all its rows would therefore push the page
    into a scroll bar before it gives up any of them; one that prefers its
    minimum and expands up to its maximum gives up rows first.

    The minimum size hint says the same: a layout prefers the larger of the
    two hints, and a list's own is 76 px in the settings dialog. A three-row
    minimum (66 px) then made the layout prefer 76, `ContentCappedGroupBox`
    counted 10 px the list never took, a label above the buttons got them,
    and the buttons moved when a download started (2026-12-08).
    """

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(super().sizeHint().width(), self.minimumHeight())

    def minimumSizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(super().minimumSizeHint().width(), self.minimumHeight())


class ContentCappedGroupBox(QtWidgets.QGroupBox):
    """A group box that grows no taller than its content.

    Its `flexible_child` prefers its minimum height but expands up to its
    maximum; a box in a layout with spare height would take that spare height
    into itself as empty space once the child is at its maximum. The cap is the
    box's preferred height with the child at its maximum, kept up to date on
    every layout request (a status line appearing changes it).
    """

    def __init__(self, title: str) -> None:
        super().__init__(title)
        self.flexible_child: QtWidgets.QWidget | None = None

    def event(self, event: QtCore.QEvent) -> bool:
        handled = super().event(event)
        if event.type() in (
            QtCore.QEvent.Type.LayoutRequest,
            QtCore.QEvent.Type.Resize,
            QtCore.QEvent.Type.Show,
        ):
            self._update_height_cap()
        return handled

    def _update_height_cap(self) -> None:
        child = self.flexible_child
        if child is None:
            return
        # At the width it has now: wrapped notes take more lines when narrow,
        # which the plain size hint (taken at the preferred width) misses.
        width = self.width()
        height = (
            self.heightForWidth(width)
            if self.hasHeightForWidth()
            else self.sizeHint().height()
        )
        cap = height - child.sizeHint().height() + child.maximumHeight()
        if cap != self.maximumHeight():
            self.setMaximumHeight(cap)


ZERO_WIDTH_SPACE = "\u200b"


class _FullTextCopyMixin:
    """Copying from a label whose painted text differs from what was set.

    `QLabel` copies from its own text control, which holds the painted text:
    the elided one (`ElidingLabel`) or one with break opportunities added
    (`WrappedStatusLabel`). The whole message, the one worth pasting into a bug
    report, must come back as written, so Copy goes through `copy_message`.
    Expects `self._full_text`.

    Both labels show text as written: a provider's error can carry markup
    (`<h1>502 Bad Gateway</h1>` from a proxy), and a `QLabel` left on
    `Qt.AutoText` drew such a message as HTML -- a heading in a status line,
    or `<br>` tags that made it taller than the buttons beside it. No caller
    sets rich text, so the format is plain for every caller.
    """

    def _show_full_text_tooltip(self) -> None:
        """The whole text as the tooltip. Qt reads a tooltip that looks like HTML
        as HTML, so such a text is escaped and keeps its line breaks."""
        text = self._full_text
        if QtGui.Qt.mightBeRichText(text):
            text = f'<span style="white-space:pre-wrap">{html.escape(text)}</span>'
        self.setToolTip(text)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.matches(QtGui.QKeySequence.Copy):
            self.copy_message()
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        menu = self._context_menu()
        menu.exec(event.globalPos())
        menu.deleteLater()

    def _context_menu(self) -> QtWidgets.QMenu:
        """`QLabel`'s own menu copies through its text control, which holds
        the elided text; this one copies through `copy_message`."""
        menu = QtWidgets.QMenu(self)
        copy_action = menu.addAction("Copy")
        copy_action.setEnabled(bool(self._full_text))
        copy_action.triggered.connect(self.copy_message)
        select_all = menu.addAction("Select All")
        select_all.setEnabled(bool(self._full_text))
        select_all.triggered.connect(self._select_all)
        return menu

    def _select_all(self) -> None:
        self.setSelection(0, len(QtWidgets.QLabel.text(self)))

    def copy_message(self) -> None:
        """Put the selected part, or the whole message, on the clipboard.

        `QLabel` copies from its own text control, which holds the elided
        text: a failed save's message, the one text worth pasting into a bug
        report, came back as its first 37 characters and an ellipsis, and
        the tooltip that holds the rest cannot be copied. A part of the
        painted text copies as selected; the whole of it, or no selection,
        copies the message as written.
        """
        selected = self.selectedText()
        painted = QtWidgets.QLabel.text(self)
        text = selected if selected and selected != painted else self._full_text
        text = text.replace(ZERO_WIDTH_SPACE, "")
        copy_text(text)


class ElidingLabel(_FullTextCopyMixin, QtWidgets.QLabel):
    """A one-line label that shortens its text to fit instead of clipping it.

    A `QLabel` with word wrap off cuts a long line at its right edge with
    nothing to show that it did, and its `minimumSizeHint` still reports the
    full text width -- so the benchmark header's status label showed 77% of a
    failure message with no ellipsis and no tooltip, and raised the settings
    dialog's own minimum width from 492 px to 1109 px the moment that message
    appeared. Word wrap is not the answer for a label that shares a fixed-height
    row with a button, because growing it moves the button.

    It is one line whatever the text holds: a failed save's exception message
    can span several lines, and shown as such the bottom status label grew
    taller than the Save and Close buttons beside it and moved them up --
    7 px at three lines, 8 px more per line after (measured).

    `text()` keeps returning the full string, so callers and tests read what was
    set rather than what happened to fit, and the whole message stays readable
    in the tooltip. Copying goes through `copy_message`, which puts the
    message as written on the clipboard: `QLabel` copies from its own text
    control, which holds the elided text.
    """

    # Which end of a too-long text is cut; a path keeps both ends (middle).
    elide_mode = QtCore.Qt.ElideRight

    def __init__(self, text: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setTextFormat(QtCore.Qt.PlainText)
        self.setWordWrap(False)
        # Ignored, not Expanding: the layout must give this label the space that
        # is left over, never widen the window to fit the text.
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = str(text)
        self._show_full_text_tooltip()
        self._apply_elide()

    def text(self) -> str:
        return self._full_text

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        single_line = " ".join(self._full_text.split())
        margins = self.contentsMargins()
        available = self.width() - margins.left() - margins.right()
        if available <= 0 or not single_line:
            super().setText(single_line)
            return
        super().setText(
            self.fontMetrics().elidedText(single_line, self.elide_mode, available)
        )


# A token longer than this with no space in it (a path, a URL) gets a break
# opportunity after each backslash and underscore: Qt breaks after a hyphen or a
# slash by itself, never after a backslash, so a Windows path stayed one unbroken
# word that a wrapped label clipped at its edge.
_UNBROKEN_TOKEN_CHARS = 30


def breakable(text: str) -> str:
    """`text` with a zero-width space after each backslash and underscore of
    every long token, so a wrapped label can break a path."""
    return " ".join(
        re.sub(r"([\\_])", r"\1" + ZERO_WIDTH_SPACE, token)
        if len(token) > _UNBROKEN_TOKEN_CHARS
        else token
        for token in text.split(" ")
    )


class WrappedStatusLabel(_FullTextCopyMixin, QtWidgets.QLabel):
    """A word-wrapped status line whose whole text is also its tooltip.

    No wrapped label may widen the dialog (`_let_wrapped_labels_narrow`), so
    an unbroken token in a status line -- a cache path, a URL in a provider's
    error -- used to be cut off at the label's edge: 110-140 px of a
    120-character path at the default width (measured). It now wraps at the
    token's backslashes and underscores (`breakable`); the tooltip still holds
    the text as written, `text()` returns it, and Copy puts it on the
    clipboard without the invisible break characters.
    """

    def __init__(self, text: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setTextFormat(QtCore.Qt.PlainText)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = str(text)
        super().setText(breakable(self._full_text))
        self._show_full_text_tooltip()

    def text(self) -> str:
        return self._full_text


class CollapsingStatusLabel(WrappedStatusLabel):
    """A `WrappedStatusLabel` that takes no room while it has nothing to say.

    For a line below the controls it reports on: its text appearing moves
    nothing above it, so it needs no reserved space.
    """

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setVisible(bool(text))

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setVisible(bool(text))


class _WheelPassthroughComboBox(QtWidgets.QComboBox):
    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        view = self.view()
        if view is not None and view.isVisible():
            super().wheelEvent(event)
            return
        event.ignore()


class _WheelPassthroughSpinBox(QtWidgets.QSpinBox):
    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        event.ignore()


class _WheelPassthroughDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        event.ignore()


_REMOTE_MODEL_LABELS: dict[str, str] = {
    "whisper-large-v3": "whisper-large-v3 (best quality, $0.111/hr)",
    "whisper-large-v3-turbo": "whisper-large-v3-turbo (faster, $0.04/hr)",
    "gpt-transcribe": "gpt-transcribe (recommended by OpenAI)",
    "assemblyai-stt-3-7": "assemblyai-stt-3-7 (latest, highest accuracy; 32 languages)",
    "universal-2": "universal-2 (fast, broad language coverage)",
    "scribe_v3": "scribe_v3 (highest published accuracy)",
    "mai-transcribe-2.5": "mai-transcribe-2.5 (65 languages)",
    "fun-asr-realtime": "fun-asr-realtime (30 languages)",
    "melia-1": "melia-1 (Auto detects the language)",
    "enhanced": "enhanced (highest accuracy; pick a language)",
    "voxtral-mini-transcribe-3-0": "voxtral-mini-transcribe-3-0 ($0.21/hr)",
    "voxtral-small-transcribe-3": (
        "voxtral-small-transcribe-3 (slightly more accurate, $0.24/hr)"
    ),
    "muse-voice-transcribe-1.0": "muse-voice-transcribe-1.0 ($0.18/hr, 25 languages)",
    "stt-async-v6": (
        "stt-async-v6 ($0.10/hr, 60 languages; streaming runs stt-rt-v6, $0.12/hr)"
    ),
    DEFAULT_GEMINI_MODEL: f"{DEFAULT_GEMINI_MODEL} (about $0.19/hr paid)",
}


_REMOTE_MODEL_CHOICES: dict[str, tuple[tuple[str, str], ...]] = {
    engine: tuple((value, _REMOTE_MODEL_LABELS.get(value, value)) for value in roster)
    for engine, roster in REMOTE_MODEL_ROSTERS.items()
}


# The data-residency region choices of each provider that has them, as
# (value, label, what the vendor guarantees for it); the field each is
# stored in is `settings_store._REMOTE_REGION_FIELDS`, the hosts and the
# vendor sentences behind each guarantee are beside the host tables in
# `config.py`. The vendor's default endpoint comes first and says so. A
# label claims no more than the vendor does: AssemblyAI's default streaming
# host routes to the US or the EU, so it is "Automatic", not "US", and
# Deepgram's default is its "global" endpoint (review of 2026-10-01).
_REMOTE_REGION_CHOICES: dict[str, tuple[tuple[str, str, str], ...]] = {
    "assemblyai": (
        (
            ASSEMBLYAI_REGION_AUTO,
            "Auto region (default)",
            (
                "AssemblyAI's default endpoints: batch is processed in the US; "
                "streaming goes to the nearest location, in the US or EU."
            ),
        ),
        (
            ASSEMBLYAI_REGION_US,
            "US region only",
            "Batch and streaming are processed only in the US.",
        ),
        (
            ASSEMBLYAI_REGION_EU,
            "EU region only",
            "Batch and streaming are processed only in the EU.",
        ),
    ),
    "deepgram": (
        (
            DEEPGRAM_REGION_GLOBAL,
            "Global region (default)",
            (
                "Deepgram's default global endpoint; Deepgram states no "
                "processing location for it."
            ),
        ),
        (
            DEEPGRAM_REGION_EU,
            "EU region",
            (
                "Deepgram's EU endpoint, which routes the traffic through the "
                "EU. It takes the same API key."
            ),
        ),
    ),
    "speechmatics": (
        ("eu1", "EU region (default)", "Jobs are created in Speechmatics' EU region."),
        ("us1", "US region", "Jobs are created in Speechmatics' US region."),
        (
            "au1",
            "Australia region",
            (
                "Jobs are created in Speechmatics' Australian region; Melia 1 "
                "is not offered there."
            ),
        ),
    ),
    "soniox": (
        (
            "us",
            "US region (default)",
            (
                "Soniox' US endpoint, the one every account has; Soniox names no "
                "default region of its own."
            ),
        ),
        (
            "eu",
            "EU region",
            (
                "Audio and transcripts are processed and stored in the EU. Needs "
                "a Soniox project created in the EU region (its own key goes in "
                "the key field; Soniox approves region access on request)."
            ),
        ),
        (
            "jp",
            "Japan region",
            (
                "Audio and transcripts are processed and stored in Japan. Needs "
                "a Soniox project created in the Japan region, with its own key."
            ),
        ),
        (
            "in",
            "India region",
            (
                "Audio and transcripts are processed and stored in India. Needs "
                "a Soniox project created in the India region, with its own key."
            ),
        ),
    ),
}


_ENGINE_CLOUD_HEADER = "Cloud"


def fill_engine_combo(combo: QtWidgets.QComboBox, engines: tuple[str, ...]) -> None:
    """The local engine, a separator, a "Cloud" header, then the providers.

    One filler for the three engine pickers (Transcription, Import Audio and
    the retranscribe dialog), so they list the engines identically. The
    header is disabled and not selectable: `QComboBox` skips such an item on
    the arrow keys and the wheel, and it carries no data, so `findData` and
    `currentData` only ever see engine ids.
    """
    remote = [engine for engine in engines if engine != DEFAULT_ENGINE]
    if DEFAULT_ENGINE in engines:
        combo.addItem(ENGINE_LABELS.get(DEFAULT_ENGINE, DEFAULT_ENGINE), DEFAULT_ENGINE)
        if remote:
            combo.insertSeparator(combo.count())
    if remote:
        combo.addItem(_ENGINE_CLOUD_HEADER)
        model = combo.model()
        header = model.item(combo.count() - 1) if hasattr(model, "item") else None
        if header is not None:
            header.setEnabled(False)
            header.setSelectable(False)
    for engine in remote:
        combo.addItem(ENGINE_LABELS.get(engine, engine), engine)


_HISTORY_TIMEZONE_LABELS: dict[str, str] = {
    "local": "Local time",
    "utc": "UTC",
}


_OVERLAY_CORNER_LABELS: dict[str, str] = {
    "top-right": "Top Right",
    "top-left": "Top Left",
    "bottom-right": "Bottom Right",
    "bottom-left": "Bottom Left",
}


_MODE_LABELS: dict[str, str] = {
    "batch": "Batch",
    "streaming": "Streaming",
}
_STREAMING_EXPERIMENTAL_LABEL = "Streaming (Experimental)"


# The mark a picker puts on the entry that is the setting's default, so a user
# can see what the app chose for them where they change it. The value itself
# comes from `config` at each call site, never written out a second time.
DEFAULT_CHOICE_MARK = "(default)"


def default_choice_label(label: str) -> str:
    """`label` as the text of the picker entry that is the default."""
    return f"{label} {DEFAULT_CHOICE_MARK}"


def without_default_mark(label: str) -> str:
    """`label` as the entry reads without the default mark."""
    suffix = f" {DEFAULT_CHOICE_MARK}"
    return label[: -len(suffix)] if label.endswith(suffix) else label


def keep_minimum_width_without_mark(combo: QtWidgets.QComboBox) -> None:
    """Do not let the default mark widen the picker's minimum width.

    A combo's minimum follows its longest entry, so a mark on the longest
    one raised a tab's content minimum width (Transcription at 13.5 pt:
    909 to 982 px, leaving 6 px before a sideways scroll bar appears next to
    a vertical one). The mark is for the reader: the width a picker is
    given when there is room is unchanged, and the minimum stays what the
    entries need without it. Called after every fill or relabel, since it
    measures the entries as they are now.
    """
    policy = combo.sizeAdjustPolicy()
    if policy == QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon:
        combo.setMinimumWidth(0)
        return
    metrics = combo.fontMetrics()
    marked = unmarked = 0
    for index in range(combo.count()):
        text = combo.itemText(index)
        marked = max(marked, metrics.horizontalAdvance(text))
        unmarked = max(unmarked, metrics.horizontalAdvance(without_default_mark(text)))
    extra = marked - unmarked
    combo.setMinimumWidth(
        max(0, combo.minimumSizeHint().width() - extra) if extra > 0 else 0
    )


def mark_default_choice(combo: QtWidgets.QComboBox, default_value: object) -> None:
    """Put the default mark on the entry holding `default_value`, once.

    A picker whose list is rebuilt calls it after each fill. An entry that is
    not there (a language the selected engine does not offer) marks nothing.
    """
    index = combo.findData(default_value)
    if index >= 0 and not combo.itemText(index).endswith(DEFAULT_CHOICE_MARK):
        combo.setItemText(index, default_choice_label(combo.itemText(index)))
    keep_minimum_width_without_mark(combo)


def mode_label(mode: str, engine: str, model: str = "") -> str:
    """The Mode picker's text: "Experimental" only where it is still true."""
    if mode == "streaming" and streaming_is_experimental(engine, model):
        text = _STREAMING_EXPERIMENTAL_LABEL
    else:
        text = _MODE_LABELS.get(mode, mode)
    return default_choice_label(text) if mode == DEFAULT_MODE else text


# UI choices for the "While busy" combo. The first element is the
# stored value: "insert"/"history"/"cancel" map to concurrent_transcription_mode
# directly; "insert_immediate" is Insert mode with immediate_background_insert.
_CONCURRENT_MODE_UI_CHOICES: tuple[tuple[str, str], ...] = (
    ("insert", "Finish previous; insert all results when idle"),
    ("insert_immediate", "Finish previous; insert each result when ready"),
    ("history", "Finish previous; save its result to history only"),
    ("cancel", "Cancel previous; keep any result that already finished"),
)
_CONCURRENT_MODE_IMMEDIATE_UI_VALUE = "insert_immediate"
# The entry the stored defaults select: the combo has no value of its own for
# "Insert mode without the immediate flag".
_CONCURRENT_MODE_DEFAULT_UI_VALUE = (
    _CONCURRENT_MODE_IMMEDIATE_UI_VALUE
    if DEFAULT_IMMEDIATE_BACKGROUND_INSERT
    else DEFAULT_CONCURRENT_TRANSCRIPTION_MODE
)


# The Run Benchmark window's device choice that measures a model on a GPU and
# on the CPU, i.e. the one a user has to pick for `auto` to learn anything.
# Named once because the Transcription tab's note tells them to pick it by
# name, and a second copy of that string would drift the moment the combo is
# reworded.
BENCHMARK_GPU_CPU_COMPARISON_LABEL = "GPU + CPU comparison"

# How the device values read in a sentence. The transcriber has its own,
# longer labels for a *running* runtime ("DirectML GPU"); these are the names
# the pickers use.
ONNX_DEVICE_LABELS: dict[str, str] = {
    "webgpu": "WebGPU",
    "dml": "DirectML",
    "cpu": "CPU",
}


def onnx_device_label(device: str) -> str:
    return ONNX_DEVICE_LABELS.get(device, device)


def onnx_device_order_text(order: tuple[str, ...]) -> str:
    """ "WebGPU, then DirectML, then CPU" -- one rendering of a device chain."""
    return ", then ".join(onnx_device_label(device) for device in order)


_PASTE_MODE_LABELS: dict[str, str] = {
    "auto": "Auto (SendInput -> WM_PASTE)",
    "wm_paste": "WM_PASTE only",
    "send_input": "SendInput only",
}


_INSERT_TARGET_LABELS: dict[str, str] = {
    "recording_window": "Window focused when the recording started",
    "current_window": "Window focused when the transcript is ready",
}


_START_BEEP_TONE_LABELS: dict[str, str] = {
    "soft": "Soft beep",
    "high": "High beep",
    "chime": "Two-tone chime",
    "system": "System notification",
}


def approximate_model_size_text(model_name: str) -> str:
    """The download size, taken from the one table that measures it.

    Never hand-written next to the name. `MODEL_ESTIMATED_SIZE_MB` is
    corrected whenever a real download disagrees with it, and a second copy in
    the picker label does not follow: `distil-large-v3.5` (retired since) read "~756 MB"
    against a measured 1516, and `large-v3-turbo` "~809 MB" against 1622, so
    the two models the label was meant to help choose between both understated
    themselves by half.

    **The table is decimal megabytes** -- it says so, and
    `model_download_progress` turns each entry into bytes with `* 1_000_000`,
    so the progress bar a user watches counts in the same unit. Dividing by
    1024 and printing "GB" therefore names neither unit: `medium` is 1531
    decimal MB = 1.53 GB = 1.43 GiB, and 1531/1024 = 1.50 is a third number.
    Deriving the label first got this wrong in the other direction from the
    defect it fixed -- `megabytes / 1024` with one decimal took the four
    labels that were already exactly right as two-decimal decimal GB down to a
    wrong one-decimal binary value: `cohere-transcribe-03-2026` `~2.13 GB` to
    `~2.1 GB`, both Granite entries `~1.84 GB` to `~1.8 GB`, and
    `canary-1b-v2` `~1.03 GB` to `~1.0 GB`. (Four, not six, and `large-v3` is
    not among them -- it read `~3 GB` by hand, so it was already imprecise
    against the 3091 MB its own download bar counts to, and the divisor only
    made it imprecise differently.)
    """
    megabytes = MODEL_ESTIMATED_SIZE_MB.get(model_name)
    if not megabytes:
        return ""
    if megabytes < 1000:
        return f"~{megabytes} MB"
    return f"~{megabytes / 1000:.2f} GB"


# Single source of truth for how a local model is named in any picker: the
# Settings General/Import tabs and the overlay's retranscribe dialog. Each
# entry is the display name plus the notes that are not the size; the size is
# derived above.
_LOCAL_MODEL_NAMES_AND_NOTES: dict[str, tuple[str, str]] = {
    "large-v3": ("large-v3", "multilingual"),
    "large-v3-turbo": ("large-v3-turbo", "multilingual, fast"),
    "cohere-transcribe-03-2026": ("Cohere Transcribe 03-2026", "ONNX/WebGPU"),
    "cohere-transcribe-2.0-nano": ("Cohere Transcribe 2 Nano", "ONNX/WebGPU"),
    "cohere-transcribe-2.0": ("Cohere Transcribe 2", "ONNX/WebGPU"),
    "granite-speech-5.0-2b": (
        "IBM Granite Speech 5.0 2B",
        "ONNX/WebGPU, punctuated",
    ),
    "nemotron-3.5-asr-streaming-0.6b-int4": (
        "NVIDIA Nemotron 3.5 ASR 0.6B",
        "true 560 ms streaming",
    ),
    # Not "fastest": `tiny` measured 0.033 RTF against Parakeet's 0.043 in
    # the same run, and the supportable claim is the narrower one recorded
    # in docs/agents/benchmark.md -- the fastest local model that transcribed
    # the recording. A picker has no room for that qualifier, so it states
    # what is unambiguous instead.
    "parakeet-tdt-0.6b-v3": ("NVIDIA Parakeet TDT 0.6B v3", "CPU, 25 languages"),
    "fluid-speech-pro": ("FluidVoice Fluid Speech Pro", "CPU, multilingual, CC-BY-4.0"),
    "granite-5.0-470m-turboctc-multi": (
        "IBM Granite Speech 5.0 470M",
        "CPU, 7 languages, punctuated",
    ),
}

# Retired models (Granite 4.1 Plus/NAR on 2026-08-26, see
# docs/granite-speech-4.1-onnx-variants.md; the English-only TurboCTC and
# Canary on 2026-11-26; Whisper `small` on 2026-12-07; `distil-large-v3.5` on
# 2026-12-08; the others on 2026-11-25). They are
# not in VALID_MODEL_SIZES, so they appear in no picker; these entries exist
# only so a history row recorded with one, and the notice that its saved
# selection moved on, read as a model name instead of a raw identifier.
_RETIRED_MODEL_LABELS: dict[str, str] = {
    "granite-speech-4.1-2b-plus": "IBM Granite Speech 4.1 2B Plus (removed)",
    "granite-speech-4.1-2b-nar": "IBM Granite Speech 4.1 2B NAR (removed)",
    "granite-4.0-1b-speech": "IBM Granite 4.0 1B Speech (removed)",
    "granite-speech-4.1-2b": "IBM Granite Speech 4.1 2B (removed)",
    "parakeet-tdt-0.6b-v3-ultra": "NVIDIA Parakeet TDT 0.6B v3 Ultra (removed)",
    "canary-1b-v2": "NVIDIA Canary 1B v2 (removed)",
    "granite-speech-5.0-470m-turboctc": (
        "IBM Granite Speech 5.0 470M English-only (removed)"
    ),
    "tiny": "tiny (removed)",
    "base": "base (removed)",
    "small": "small (removed)",
    "medium": "medium (removed)",
    "distil-large-v3.5": "distil-large-v3.5 (removed)",
}


def _build_local_model_labels() -> dict[str, str]:
    labels: dict[str, str] = {}
    for name, (display, note) in _LOCAL_MODEL_NAMES_AND_NOTES.items():
        details = ", ".join(
            part for part in (approximate_model_size_text(name), note) if part
        )
        labels[name] = f"{display} ({details})" if details else display
    labels.update(_RETIRED_MODEL_LABELS)
    return labels


LOCAL_MODEL_LABELS: dict[str, str] = _build_local_model_labels()


def local_model_precision_label(model_name: str) -> str:
    precision = LOCAL_ONNX_MODEL_PRECISION.get(model_name, "")
    if not precision:
        return ""
    return precision.upper()


def local_model_label(model_name: str) -> str:
    label = LOCAL_MODEL_LABELS.get(model_name, model_name)
    precision = local_model_precision_label(model_name)
    if precision:
        label = f"{label} [{precision}]"
    # The row stays in every picker so that a stored selection still shows up
    # as itself; what it cannot do is said on the row, and the reason in the
    # note under the model picker.
    if local_runtime_support.unavailable_reason(model_name):
        label += local_runtime_support.UNAVAILABLE_LABEL_SUFFIX
    return label


def local_model_short_label(model_name: str) -> str:
    """The model's name without the size/runtime/precision parenthetical.

    `local_model_label` builds the whole combo entry -- "Cohere Transcribe
    03-2026 (~2.1 GB, ONNX/WebGPU) [Q4]" -- which is right in a list and
    wrong inside a sentence. Prose that has to name the selected model wants
    the part the user recognises, not the raw settings id (which does not
    match anything on screen) and not the full entry.
    """
    label = LOCAL_MODEL_LABELS.get(model_name, model_name)
    return label.split(" (", 1)[0].strip() or label


# What a move's target gains over the model it replaces, said in the notice
# only (the picker label stays short): the English-only TurboCTC and its
# multilingual successor carry the same display name.
_MOVE_TARGET_DETAIL: dict[str, str] = {GRANITE_CTC_MODEL_SIZE: "seven languages"}


def _streaming_to_batch_line() -> str:
    """The notice line of a Whisper choice moved from Streaming to Batch: what
    happened, why (the measured error rates in docs/agents/streaming.md: 1.7
    to 6 times batch mode's), and what streams. Built per call because the
    phrase is."""
    return (
        "Whisper no longer streams, so Mode is now Batch (same model): its live "
        "text had up to six times the word errors of Batch. Streaming works "
        f"with {streaming_engines_phrase()}."
    )


def model_move_notice_title(moves: list[dict[str, str]]) -> str:
    """The balloon title for the moves one notice announces."""
    if moves and all(is_mode_move(move) for move in moves):
        return "Dictation mode changed"
    return "Speech model updated"


def model_move_notices(
    moves: list[dict[str, str]],
    *,
    successor_on_disk: bool,
    offline_mode: bool,
    limit: int = TRAY_MESSAGE_MAX_CHARS,
) -> list[tuple[str, list[dict[str, str]]]]:
    """The tray notices for the retired-model moves a start found, with the
    moves each one announces.

    One line per move, local first. The lines go into one notice while they fit
    in `limit` (the tray cuts a longer balloon off mid-word); otherwise into as
    few as it takes, never splitting a line, and the caller shows them one after
    the other.


    A model is named by what the pickers call it, never by its settings id. The
    local line also says what the app does next, because the successor is
    usually not on this PC: it is being downloaded (and dictation works when
    that has finished), or, with "Never download models" on, where the user
    fetches it. A successor already on disk needs neither.
    """
    lines: list[tuple[str, dict[str, str]]] = []
    for move in moves:
        if is_mode_move(move):
            lines.append((_streaming_to_batch_line(), move))
            continue
        if move["engine"] != DEFAULT_ENGINE:
            lines.append((remote_move_line(move), move))
            continue
        old = local_model_short_label(move["from"])
        new = local_model_short_label(move["to"])
        if move["to"] in _MOVE_TARGET_DETAIL:
            new = f"{new} ({_MOVE_TARGET_DETAIL[move['to']]})"
        line = (
            f"{ENGINE_LABELS[DEFAULT_ENGINE]}: {old} is no longer offered, "
            f"your choice is now {new}."
        )
        size = approximate_model_size_text(move["to"])
        size = f" ({size})" if size else ""
        if offline_mode and not successor_on_disk:
            line += (
                f' "{NEVER_DOWNLOAD_LABEL}" is on: download it{size} under Settings > Models,'
                " or choose another model."
            )
        elif not successor_on_disk:
            line += f" Downloading it now{size}; dictation works when it is done."
        lines.append((line, move))
    # Local first, as `retired_model_moves` orders them, and the mode move last.
    notices: list[tuple[str, list[dict[str, str]]]] = []
    for line, move in lines:
        if notices and len(notices[-1][0]) + 1 + len(line) <= limit:
            text, shown = notices[-1]
            notices[-1] = (f"{text}\n{line}", [*shown, move])
        else:
            notices.append((line, [move]))
    return notices


# How a model id outside a cloud engine's roster is labelled in a picker
# (docs/agents/remote-providers.md, "A typed model id"). Neither says "new":
# the app cannot know whether a vendor's id is newer than its roster.
UNTESTED_MODEL_SUFFIX = "not tested with this app version"
LISTED_MODEL_SUFFIX = "from the vendor's list, not tested with this app version"


def model_choices_for_engine(
    engine: str,
    kept_models: tuple[str, ...] = (),
    listed_models: tuple[str, ...] = (),
) -> tuple[tuple[str, str], ...]:
    """``(value, label)`` pairs of the models ``engine`` can transcribe with.

    The custom endpoint and OpenRouter have no roster: the service decides what
    it offers, so their choices are ``kept_models`` (the stored model) and
    ``listed_models`` (what the last Refresh fetched), in order, blanks and
    repeats dropped. OpenRouter resolves stored retirements to their successors
    and skips retired ids in the list. A cloud engine with a roster offers it
    first, then each novel kept id (the stored choice, a typed one, a history
    entry's), then each listed id `offered_listed_model` lets through. Both
    kinds of extra ids are marked as untested with this app version.
    """
    normalized = str(engine or "").strip().lower()
    if normalized == DEFAULT_ENGINE:
        return tuple((value, local_model_label(value)) for value in VALID_MODEL_SIZES)
    if normalized == "openrouter":
        kept_models = tuple(
            retired_remote_successor(normalized, model) or model
            for model in kept_models
        )
        listed_models = tuple(
            model for model in listed_models if offered_listed_model(normalized, model)
        )
    if normalized in LISTED_MODEL_ENGINES:
        values = dict.fromkeys(
            str(model or "").strip() for model in (*kept_models, *listed_models)
        )
        return tuple((value, value) for value in values if value)
    roster = _REMOTE_MODEL_CHOICES.get(normalized, ())
    if not roster:
        return ()
    choices = list(roster)
    seen = {value.casefold() for value, _label in roster}
    offered = [
        str(model or "").strip()
        for model in listed_models
        if offered_listed_model(normalized, str(model or ""))
    ]
    from_list = {value.casefold() for value in offered}
    # A kept id the stored vendor list holds (a saved pick from it) keeps
    # that list's label after a reopen.
    candidates = [
        (
            value,
            LISTED_MODEL_SUFFIX
            if value.casefold() in from_list
            else UNTESTED_MODEL_SUFFIX,
        )
        for value in (str(model or "").strip() for model in kept_models)
        if is_typed_remote_model(normalized, value)
    ] + [(value, LISTED_MODEL_SUFFIX) for value in offered]
    for value, suffix in candidates:
        if value.casefold() in seen:
            continue
        seen.add(value.casefold())
        choices.append((value, f"{value} ({suffix})"))
    return tuple(choices)


# Said where the engine is chosen (the Transcription tab's model note) and in
# the Providers row's tooltip: the user's audio reaches the vendor of whichever
# model they type, through OpenRouter.
OPENROUTER_AUDIO_NOTE = (
    "Audio is sent to OpenRouter, which forwards it to the vendor of the model "
    "you pick."
)

# What Google's Gemini API terms say about the audio (read 2026-12-08,
# https://aistudio.google.com/docs/terms, "How Google Uses Your Data"): content
# sent on the unpaid tier is used to improve Google's products and may be read
# by human reviewers; on the paid tier it is not; in the EEA, Switzerland and
# the UK the paid-tier terms cover unpaid use too. The short form goes where
# the engine is chosen (the Transcription tab's model note), the long one into
# the Providers row's tooltip.
GEMINI_FREE_TIER_NOTE = (
    "Google's free tier uses the audio to improve Google's products (not in "
    "the EEA, Switzerland or the UK); the paid tier does not."
)
GEMINI_DATA_USE_NOTE = (
    "On Google's free tier, Google uses the audio and the transcript to improve "
    "its products, and human reviewers may read them; on the paid tier it does "
    "not. In the EEA, Switzerland and the UK the paid-tier terms apply to free "
    "use too (Gemini API terms, aistudio.google.com/docs/terms)."
)

_DEFAULT_SETTINGS_DIALOG_SIZE = QtCore.QSize(860, 1010)


_DIALOG_SCREEN_MARGIN = 48


_COMPACT_LIST_ITEM_STYLESHEET = "QListWidget::item { padding: 0px 4px; }"


_COMPACT_LIST_ROW_EXTRA_PX = 4


_COMPACT_TABLE_ROW_EXTRA_PX = 4


def compact_table_row_height(widget: QtWidgets.QTableWidget) -> int:
    """Row height of the dialog's compact tables.

    A free function rather than a `SettingsDialog` method: the benchmark
    results panel uses it too and is a plain widget, embedded both in the
    dialog and in a window of its own.
    """
    return max(widget.fontMetrics().height() + _COMPACT_TABLE_ROW_EXTRA_PX, 18)


_LOCAL_MODEL_AUTO_REFRESH_DELAY_MS = 150


_PROVIDER_STATUS_BADGE_TEXTS = (
    "Not configured",
    "Unsaved input",
    "Will clear on Save",
    "Stored securely",
    "Secure (legacy)",
    "Stored insecurely",
    "Insecure disabled",
)


_PROVIDER_STATUS_BADGE_HORIZONTAL_PADDING_PX = 16


_REMOTE_PROVIDER_LABEL_EXTRA_PX = 18


_REMOTE_PROVIDER_GRID_SPACING_PX = 12


_GENERAL_FORM_LABEL_EXTRA_PX = 12


_FIELD_HINT_MIN_WIDTH_PX = 460


# Hint and note text is drawn a little smaller than the dialog's own font. It
# was a stylesheet `font-size: 11px`, a pixel size, which stays 11 px when
# Windows' "Text size" raises the application font: at 13.5 pt every control
# grew by half and the hints did not grow at all. 0.92 is the ratio that size
# had at the default 9 pt (11 px against 12 px), so the default rendering is
# unchanged: both measure a 15 px line.
_HINT_FONT_SCALE = 0.92


def hint_font() -> QtGui.QFont:
    """The application font scaled down for hints and notes."""
    font = QtGui.QFont(QtWidgets.QApplication.font())
    point_size = font.pointSizeF()
    if point_size > 0:
        font.setPointSizeF(point_size * _HINT_FONT_SCALE)
    elif font.pixelSize() > 0:
        font.setPixelSize(max(1, round(font.pixelSize() * _HINT_FONT_SCALE)))
    return font


def unlabelled_row_label() -> QtWidgets.QLabel:
    """An empty label widget for a form row that has no label text.

    `QFormLayout.addRow("", field)` creates no label widget at all, and a row
    without one does not honour height-for-width: the row keeps the height its
    word-wrapped hint needs at the hint's minimum width. Measured on the
    Transcription and Audio tabs, that was a 15 px blank line under four
    checkbox hints at every dialog width. An empty `QLabel` in the label column
    makes the row wrap like every labelled one (verified with a probe: 30 px
    against 15 px for the same one-line hint).
    """
    return QtWidgets.QLabel("")


_ACTION_ROW_SPACING_PX = 8


def configure_button_row(
    layout: QtWidgets.QHBoxLayout,
    *,
    spacing: int = _ACTION_ROW_SPACING_PX,
) -> None:
    """Give an action row explicit spacing instead of the platform default.

    A free function for the same reason as `compact_table_row_height` above:
    the benchmark results window builds an action row and is not a
    `SettingsDialog`.
    """
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)


_INLINE_FIELD_BUTTON_SPACING_PX = 6


_REMOTE_MODEL_DEFAULTS: dict[str, str] = {
    **DEFAULT_REMOTE_MODELS,
    # Free text: there is no default model for an endpoint the app does not
    # know.
    "custom": "",
}


def remote_model_values(settings: object) -> dict[str, str]:
    """Each remote engine's stored model, keyed by engine.

    Read through `settings_store._REMOTE_MODEL_FIELDS`, the one map of which
    field holds which engine's model, so a new engine needs no entry here.
    """
    return {
        engine: str(
            getattr(settings, field, "") or _REMOTE_MODEL_DEFAULTS.get(engine, "")
        )
        for engine, field in _REMOTE_MODEL_FIELDS.items()
    }


@dataclass(frozen=True)
class _RemoteProviderInfo:
    """One row in the canonical remote-provider table.

    ``title`` is the short name of the provider's row on the Providers tab;
    ``label`` is the longer display label used in status/import text (falls
    back to ``name`` elsewhere via :func:`_remote_provider_label`).
    """

    name: str
    title: str
    label: str


# Single source of truth for the remote providers and their UI order.
# Every other provider-name list/order in the settings dialog derives from
# this tuple instead of repeating it.
_REMOTE_PROVIDERS: tuple[_RemoteProviderInfo, ...] = (
    _RemoteProviderInfo("assemblyai", "AssemblyAI", "AssemblyAI"),
    _RemoteProviderInfo("groq", "Groq", "Groq"),
    _RemoteProviderInfo("openai", "OpenAI", "OpenAI"),
    _RemoteProviderInfo("deepgram", "Deepgram", "Deepgram"),
    _RemoteProviderInfo("elevenlabs", "ElevenLabs", "ElevenLabs"),
    _RemoteProviderInfo("azure", "Azure", "Azure LLM Speech"),
    _RemoteProviderInfo("funasr", "Fun-ASR", "Fun-ASR (Alibaba)"),
    _RemoteProviderInfo("speechmatics", "Speechmatics", "Speechmatics"),
    _RemoteProviderInfo("mistral", "Mistral", "Mistral (Voxtral)"),
    _RemoteProviderInfo("meta", "Meta", "Meta (Muse Voice)"),
    _RemoteProviderInfo("openrouter", "OpenRouter", "OpenRouter"),
    _RemoteProviderInfo("soniox", "Soniox", "Soniox"),
    _RemoteProviderInfo("gemini", "Gemini", "Google Gemini"),
    _RemoteProviderInfo("custom", "Custom", "Custom endpoint"),
)


_REMOTE_PROVIDER_LABELS: dict[str, str] = {
    provider.name: provider.label for provider in _REMOTE_PROVIDERS
}


def _remote_provider_label(name: str) -> str:
    return _REMOTE_PROVIDER_LABELS.get(name, name)


_REMOTE_API_KEY_PROVIDERS: tuple[str, ...] = tuple(
    provider.name for provider in _REMOTE_PROVIDERS
)


_LOCAL_MODEL_SCAN_SESSION_CACHE: dict[str, list[str]] = {}


_LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS: set[str] = set()


def _set_transcriber_progress_callback(
    transcriber: object,
    callback: Callable[[str], None],
) -> None:
    setter = getattr(transcriber, "set_progress_callback", None)
    if callable(setter):
        setter(callback)


BENCHMARK_STATUS_LABELS = {
    "running": "Running",
    "completed": "Completed",
    "completed_with_errors": "Completed with errors",
    "canceled": "Canceled",
    "failed": "Failed",
}


def _benchmark_status_text(status: str) -> str:
    return BENCHMARK_STATUS_LABELS.get(
        str(status or "").strip().lower(), str(status or "")
    )


def _benchmark_history_label(entry: BenchmarkHistoryEntry) -> str:
    models = ", ".join(entry.options.model_names[:3])
    if len(entry.options.model_names) > 3:
        models = f"{models}, ..."
    fastest = min(
        (case for case in entry.cases if case.error is None and case.runs),
        key=lambda case: case.avg_seconds,
        default=None,
    )
    speed = ""
    if fastest is not None:
        speed = f" | fastest {fastest.model} {_format_seconds(fastest.avg_seconds)}"
    status = _benchmark_status_text(entry.status)
    return f"{entry.created_at} | {status} | {models or 'no models'}{speed}"


def _qt_hotkey_sequence_to_app_hotkey(
    sequence: QtGui.QKeySequence,
) -> str:
    text = sequence.toString(QtGui.QKeySequence.PortableText)
    return _qt_hotkey_text_to_app_hotkey(text)


def _qt_hotkey_text_to_app_hotkey(text: str) -> str:
    if not text:
        return ""

    first = text.split(",")[0].strip()
    if not first:
        return ""

    token_map = {
        "CTRL": "Ctrl",
        "ALT": "Alt",
        "SHIFT": "Shift",
        "META": "Win",
        "ESCAPE": "Esc",
        "RETURN": "Enter",
    }
    tokens = [token.strip() for token in first.split("+") if token.strip()]
    normalized: list[str] = []
    for token in tokens:
        upper = token.upper()
        if upper in token_map:
            normalized.append(token_map[upper])
            continue
        if len(token) == 1:
            normalized.append(token.upper())
            continue
        normalized.append(token)

    return "+".join(normalized)


def _app_hotkey_to_qt_hotkey_text(text: str) -> str:
    if not text:
        return ""

    token_map = {
        "WIN": "Meta",
        "ESC": "Escape",
    }
    tokens = [token.strip() for token in text.split("+") if token.strip()]
    normalized: list[str] = []
    for token in tokens:
        upper = token.upper()
        normalized.append(token_map.get(upper, token))
    return "+".join(normalized)


def _hotkeys_conflict(first: str, second: str) -> bool:
    left = _hotkey_token_set(first)
    right = _hotkey_token_set(second)
    if not left or not right:
        return False
    if left == right:
        return True
    return left.issubset(right) or right.issubset(left)


def _hotkey_token_set(value: str) -> set[str]:
    return {
        token.strip().upper() for token in str(value or "").split("+") if token.strip()
    }
