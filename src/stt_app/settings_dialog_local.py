"""Settings dialog: local mixin (split from settings_dialog.py)."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import NamedTuple

from PySide6 import QtCore, QtGui, QtWidgets

from . import local_runtime_support
from .config import (
    DEFAULT_LOCAL_ONNX_DEVICE,
    DEFAULT_MODEL_SIZE,
    DOC_MODELS_PATH,
    LOCAL_ONNX_MODEL_RUNTIME_LABELS,
    LOCAL_WEBGPU_DEVICE_POLICIES,
    LOCAL_WEBGPU_MODEL_SIZES,
    MODEL_ESTIMATED_SIZE_MB,
    MODEL_FOLDER_LABEL,
    NEVER_DOWNLOAD_LABEL,
    RETIRED_LOCAL_MODEL_REPOS,
    VALID_MODEL_SIZES,
    supports_streaming,
)
from .dialog_style import make_label_selectable
from .file_lock import FileLockUnavailable
from .gui_thread import GuiThreadReporter
from .local_model_download import (
    model_download_process_error,
    model_download_process_mirror_host,
    model_download_process_progress,
    release_model_download_process,
    terminate_model_download_process,
)
from .model_download_coordinator import (
    ACQUIRE_JOINED,
    ModelCacheBusy,
    ModelDownloadCanceled,
    model_download_coordinator,
)
from .model_download_progress import (
    format_download_queue_line,
    format_model_download_progress,
)
from .settings_dialog_helpers import (
    _INLINE_FIELD_BUTTON_SPACING_PX,
    _LOCAL_MODEL_SCAN_SESSION_CACHE,
    _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS,
    _THREAD_START_ERRORS,
    CollapsingStatusLabel,
    ContentCappedGroupBox,
    ElidingLabel,
    MinimumHeightHintListWidget,
    _emit_background_signal,
    _WheelPassthroughComboBox,
    hint_font,
    local_model_short_label,
    mark_default_choice,
    unlabelled_row_label,
)
from .transcriber.local_webgpu_asr import default_hf_cache_dir
from .ui_feedback import restore_vertical_scrollbar

_logger = logging.getLogger(__name__)

# Vertical breathing room inside the download bar, on top of the font's own
# height. Four pixels of it are the 1 px border plus the 1 px groove inset on
# each side; the rest keeps the percentage off the rounded ends.
_DOWNLOAD_PROGRESS_BAR_PADDING_PX = 8

# The dialog's own accent (`#1a73e8`, the selected tab's underline) on a
# neutral groove, with the same 4 px radius the rest of the dialog uses.
_DOWNLOAD_PROGRESS_BAR_STYLESHEET = """
QProgressBar {
    border: 1px solid #bbb;
    border-radius: 4px;
    background: #f0f0f0;
    color: #0d47a1;
    text-align: center;
}
QProgressBar::chunk {
    border-radius: 3px;
    background: #1a73e8;
}
"""


# Mirrors the Benchmark tab's ONNX Device choices so a device proven faster in a
# benchmark can be selected for daily dictation with the same wording.
_LOCAL_ONNX_DEVICE_CHOICES: tuple[tuple[str, str], ...] = (
    ("Auto (WebGPU -> DirectML -> CPU)", "auto"),
    ("GPU only (WebGPU -> DirectML)", "gpu"),
    ("WebGPU only", "webgpu"),
    ("DirectML only", "dml"),
    ("CPU only", "cpu"),
)


def _facade():
    """Return the settings_dialog facade module.

    Imported lazily so this mixin module has no import-time dependency on the
    facade (which imports this module), and so the monkeypatched
    ``stt_app.settings_dialog.<name>`` functions still resolve at call time.
    """
    import stt_app.settings_dialog as facade

    return facade


# A `QMessageBox` does not scroll, and the folder list is its *main* text, not
# its informative text. The Local tab uses `ExtendedSelection`, so "every
# installed model" is one Ctrl+A away: 13 models x up to 4 folders each (two
# cache layouts x Model Dir and the default cache) is 52 folders.
#
# Measured on a real `QMessageBox` on this desktop, uncapped, for two path
# shapes -- a short `D:\m\0` and a real one
# (`C:\Users\thoma\.cache\huggingface\hub\models--onnx-community--...`):
#
#     folders     short           real
#           8     292 x 277 px    500 x 405 px
#          28     292 x 597       500 x 1045
#          52     292 x 981       500 x 1813
#
# Three things that earlier versions of this comment got wrong, all from
# measuring only the short shape. The width is *not* constant and does not
# track the longest line: 292 px for short paths, 500 px for real ones, which
# is Qt's own soft-wrap limit rather than any property of the text. A real
# path does wrap, so it costs 32 px per folder here, not 16. And 52 folders is
# 981 px in the best case, not 931 -- it crosses a 1080p desktop's usable
# ~1040 px at about 56 short folders and at **28** real ones, which is 7
# models, not a hypothetical future.
#
# With the cap the box stays 165-405 px for every count and both shapes. So it
# is not only about readability at a glance: today's worst case genuinely runs
# off a 1080p screen.
_MAX_LISTED_DELETE_FOLDERS = 8


def _describe_doomed_folders(doomed: list[str]) -> str:
    """Name the folders a delete will remove, in bounded text.

    Below the cap every folder is named, which is the ordinary case and the
    reason this text exists at all: the inventory searches the Model Dir *and*
    the default Hugging Face cache, so a row can mean a copy in either, and the
    shared cache holds models other tools put there.

    Above it the parent directories are named with a count each, which answers
    the same question -- *which disk* -- in a constant number of lines.
    """
    if not doomed:
        return ""
    unique = sorted(dict.fromkeys(doomed))
    if len(unique) <= _MAX_LISTED_DELETE_FOLDERS:
        listed = "\n".join(f"    {path}" for path in unique)
        return f"\n\nThese folders will be deleted:\n{listed}"

    counts: dict[str, int] = {}
    for path in unique:
        parent = str(Path(path).parent)
        counts[parent] = counts.get(parent, 0) + 1
    listed = "\n".join(
        f"    {count} folder{'s' if count != 1 else ''} in {parent}"
        for parent, count in sorted(counts.items())
    )
    return f"\n\n{len(unique)} folders will be deleted:\n{listed}"


# How `_canceled_drain_summary` names each kind of drain event, and how the
# names of one group are joined (failures carry a ": detail" of their own).
_DRAIN_EVENT_LABELS = {
    "downloaded": ("Downloaded", ", "),
    "failed": ("Failed", " | "),
    "canceled": ("Canceled", ", "),
    "removed": ("Removed from the queue", ", "),
}


def _names_phrase(names: list[str]) -> str:
    """'a', 'a and b', 'a, b and c': several models in one sentence."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


# What one queue entry did about its partial `*.incomplete` files.
_CLEANUP_NONE = "none"  # no cleanup decision arose: nothing was interrupted
_CLEANUP_RAN = "ran"  # the disk was read; `files` says what came off it
# Another caller is parked on this model; see `_cleanup_unless_awaited` for
# what it can and cannot resume from.
_CLEANUP_KEPT = "kept"
_CLEANUP_SKIPPED = "skipped"  # cancelled before it ever held the download slot


class _CleanupOutcome(NamedTuple):
    """What one entry's partial-file cleanup did, for the drain's summary.

    A state and not just a count, because "No incomplete files remained." is
    a statement about a disk somebody read, and three paths reached the drain
    with zero files having read nothing at all: `_cleanup_unless_awaited`
    deliberately keeps the partials when another caller is parked to resume
    them (`_CLEANUP_KEPT`, logged as `local_model_download_partials_kept`);
    the `ModelDownloadCanceled` arm of `_download_local_model_in_subprocess`
    never gets that far because the entry was still waiting for the slot
    (`_CLEANUP_SKIPPED`); and an entry that simply finished, failed or joined
    another caller's download never had a partial file to consider at all
    (`_CLEANUP_NONE`, the default, which the summary answers with silence).
    """

    state: str = _CLEANUP_NONE
    removed_files: int = 0
    removed_bytes: int = 0
    # Partials a run could not remove -- held by another program -- which
    # the drain names rather than reporting the disk as empty.
    left_files: int = 0


# Rows of the model list that stay visible when the page is short. Three since
# the roster shrank to eight (2026-12-08): the list must be able to give up
# more rows than a download's area with a four-line error takes
# (docs/agents/settings-dialog.md).
_LOCAL_LIST_MIN_ROWS = 3


class _LocalModelsMixin:
    def _build_local_tab(self) -> None:
        tab, content = self._create_scroll_tab()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        # One "&": a QLabel without a buddy shows "&&" as two characters (the
        # doubling is for group-box titles and buttons, which take mnemonics).
        self.local_active_model_note = QtWidgets.QLabel(
            "This tab downloads and removes local models. The one that runs is "
            "selected on the Transcription tab (Engine & Mode)."
        )
        self.local_active_model_note.setWordWrap(True)
        self._style_note_label(self.local_active_model_note)
        layout.addWidget(self.local_active_model_note)

        form = QtWidgets.QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)

        self.model_dir_edit = QtWidgets.QLineEdit()
        # The folder Hugging Face downloads into while this is empty, resolved
        # the way every download and the inventory resolve it.
        self.model_dir_edit.setPlaceholderText(f"Default: {default_hf_cache_dir()}")
        self.model_dir_edit.setToolTip(
            "Custom folder for model storage (download_root).\n"
            "When set, all models are cached here instead of the default \n"
            "HuggingFace cache (~/.cache/huggingface/hub/).\n"
            "Use the download script: python scripts/download_model.py"
        )
        self.model_dir_browse = QtWidgets.QPushButton("Browse...")
        # A minimum, not a fixed width: at 13.5 pt the caption needs 91 px and
        # a fixed 80 cut it off.
        self.model_dir_browse.setMinimumWidth(80)
        self.model_dir_browse.clicked.connect(self._browse_model_dir)
        self.model_dir_edit.textChanged.connect(self._on_model_dir_changed)
        self._match_field_button_height(self.model_dir_edit, self.model_dir_browse)
        model_dir_layout = QtWidgets.QHBoxLayout()
        self._configure_button_row(
            model_dir_layout,
            spacing=_INLINE_FIELD_BUTTON_SPACING_PX,
        )
        model_dir_layout.addWidget(self.model_dir_edit, 1)
        model_dir_layout.addWidget(self.model_dir_browse)
        self.model_dir_hint_label = QtWidgets.QLabel(
            "Leave empty to use the default folder. A different folder takes "
            "new downloads instead, for example to keep several GB of models "
            "on another drive."
        )
        self.model_dir_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.model_dir_hint_label)
        model_dir_row = QtWidgets.QWidget()
        model_dir_row.setLayout(model_dir_layout)
        form.addRow(
            MODEL_FOLDER_LABEL,
            self._field_with_hint(model_dir_row, self.model_dir_hint_label),
        )

        self.offline_mode_checkbox = QtWidgets.QCheckBox(
            f"{NEVER_DOWNLOAD_LABEL} (use only those on disk)"
        )
        self.offline_mode_checkbox.setToolTip(
            "When enabled, no local engine downloads anything: faster-whisper, "
            "Nemotron, Parakeet and the ONNX/WebGPU models all load from "
            "the cache only. The selected model must already be present (see "
            "README for offline setup instructions)."
        )
        # What it leaves alone is the surprise: the name suggests a machine
        # that is offline, and it is not (`main.py` runs the update check
        # either way; a cloud engine uploads the recording as usual).
        self.offline_mode_hint_label = QtWidgets.QLabel(
            "Only stops model downloads. With a cloud engine selected, "
            "recordings are still sent to that provider, and the update check "
            "still goes online."
        )
        self.offline_mode_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.offline_mode_hint_label)
        form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                self.offline_mode_checkbox, self.offline_mode_hint_label
            ),
        )

        layout.addLayout(form)

        # --- Local runtime: how a local model runs, not which one ---
        # The ONNX Device row used to sit on the Transcription tab between
        # Model and Language, where it is disabled for every Whisper model and
        # every cloud engine; it is a set-and-forget choice about the machine,
        # which is what this tab is about.
        self.local_runtime_box = QtWidgets.QGroupBox("Local runtime")
        runtime_form = QtWidgets.QFormLayout(self.local_runtime_box)
        runtime_form.setHorizontalSpacing(10)
        runtime_form.setVerticalSpacing(10)

        self.local_onnx_device_combo = _WheelPassthroughComboBox()
        for label, value in _LOCAL_ONNX_DEVICE_CHOICES:
            if value in LOCAL_WEBGPU_DEVICE_POLICIES:
                self.local_onnx_device_combo.addItem(label, value)
        mark_default_choice(self.local_onnx_device_combo, DEFAULT_LOCAL_ONNX_DEVICE)
        self.local_onnx_device_combo.currentIndexChanged.connect(
            self._on_local_onnx_device_changed
        )
        self.local_onnx_device_note_label = QtWidgets.QLabel("")
        self.local_onnx_device_note_label.setWordWrap(True)
        self._style_field_hint_label(self.local_onnx_device_note_label)
        # Two lines, though every note now starts with the model's name (the
        # model is picked on another tab): measured over all 23 notes the row
        # can show, the longest needs two lines at the dialog's minimum width
        # at 9, 11.25 and 13.5 pt, because that minimum now covers the tab bar.
        self._reserve_dynamic_hint_height(self.local_onnx_device_note_label)
        # The row stays present and only changes enabled state, so selecting a
        # model that ignores it never shifts the fields below.
        runtime_form.addRow(
            "ONNX Device",
            self._field_with_hint(
                self.local_onnx_device_combo,
                self.local_onnx_device_note_label,
            ),
        )

        self.keep_onnx_model_loaded_checkbox = QtWidgets.QCheckBox(
            "Keep Cohere/Granite ONNX model loaded after dictation"
        )
        self.keep_onnx_model_loaded_checkbox.setToolTip(
            "Keeps the last ONNX runtime process alive so every following "
            "dictation skips the model load. Turn it off if RAM or GPU memory "
            "pressure matters more than the delay before each transcription."
        )
        # Never greyed out for the selected model: an import or a History
        # retranscription picks its own engine and model and reads this value
        # as it stands (docs/agents/settings-dialog.md, "Round 41"). So one
        # static sentence says where it applies.
        webgpu_models = " and ".join(
            local_model_short_label(model) for model in LOCAL_WEBGPU_MODEL_SIZES
        )
        self.keep_onnx_model_loaded_note = QtWidgets.QLabel(
            f"Applies to {webgpu_models}, for dictation, imports and "
            "retranscriptions alike. On by default. Without it every run "
            "reloads the model, which can hold several GB of RAM/VRAM while "
            "loaded. Nemotron and the Whisper sizes stay loaded either way. "
            "Benchmarks always close each case after measuring it."
        )
        self.keep_onnx_model_loaded_note.setWordWrap(True)
        self._style_field_hint_label(self.keep_onnx_model_loaded_note)
        runtime_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                self.keep_onnx_model_loaded_checkbox,
                self.keep_onnx_model_loaded_note,
            ),
        )
        layout.addWidget(self.local_runtime_box)
        # One label column for both forms, as on the three form tabs: the
        # offline and keep-loaded checkboxes then line up, 30 px apart before.
        self._apply_shared_form_label_width((form, runtime_form))

        # Unified local models section
        self.local_models_box = ContentCappedGroupBox("Local Models")
        local_models_layout = QtWidgets.QVBoxLayout(self.local_models_box)
        local_models_layout.setSpacing(4)
        self.local_models_label = QtWidgets.QLabel("Scanning...")
        self.local_models_label.setWordWrap(True)
        local_models_layout.addWidget(self.local_models_label)

        self.local_models_scan_status_label = QtWidgets.QLabel("")
        make_label_selectable(self.local_models_scan_status_label)
        self.local_models_scan_status_label.setWordWrap(True)
        self._style_note_label(self.local_models_scan_status_label)
        local_models_layout.addWidget(self.local_models_scan_status_label)

        download_hint = QtWidgets.QLabel(
            "Select models to download or delete. Downloads run one at a time; "
            "you can add more models to the queue while one is active. Green "
            "entries are already cached locally. ONNX models use a Node.js "
            "local runtime."
        )
        download_hint.setWordWrap(True)
        self._style_note_label(download_hint)
        local_models_layout.addWidget(download_hint)

        self.local_models_list = MinimumHeightHintListWidget()
        self.local_models_box.flexible_child = self.local_models_list
        # Explorer-style selection (Shift for ranges, Ctrl for toggles), like
        # every other multi-select list in the app.
        self.local_models_list.setSelectionMode(
            QtWidgets.QAbstractItemView.ExtendedSelection
        )
        self._configure_compact_list_widget(self.local_models_list, expand=True)
        self.local_models_list.itemSelectionChanged.connect(
            self._update_local_model_actions
        )
        self.local_models_list.currentItemChanged.connect(
            self._keep_current_model_row_in_the_page
        )
        local_models_layout.addWidget(self.local_models_list)

        manage_buttons = QtWidgets.QHBoxLayout()
        self._configure_button_row(manage_buttons)
        self.refresh_local_models_button = QtWidgets.QPushButton("Refresh")
        self.refresh_local_models_button.clicked.connect(
            self._refresh_local_model_views
        )
        # "/ Queue" is what a download does while another one runs, which
        # the hint above says. With it this row set the tab's minimum width:
        # 709 px at 9 pt against 617 px now (measured on the page).
        self.download_selected_models_button = QtWidgets.QPushButton(
            "Download Selected"
        )
        self.download_selected_models_button.clicked.connect(
            self._download_selected_local_models
        )
        self.download_all_missing_models_button = QtWidgets.QPushButton(
            "Download All Missing"
        )
        self.download_all_missing_models_button.clicked.connect(
            self._download_all_missing_local_models
        )
        self.cancel_model_downloads_button = QtWidgets.QPushButton("Cancel Downloads")
        self.cancel_model_downloads_button.setEnabled(False)
        self.cancel_model_downloads_button.clicked.connect(
            self._cancel_local_model_downloads
        )
        self.delete_selected_model_button = QtWidgets.QPushButton("Delete Selected")
        self.delete_selected_model_button.setEnabled(False)
        self.delete_selected_model_button.clicked.connect(
            self._delete_selected_cached_model
        )
        manage_buttons.addWidget(self.refresh_local_models_button)
        manage_buttons.addWidget(self.download_selected_models_button)
        manage_buttons.addWidget(self.download_all_missing_models_button)
        manage_buttons.addWidget(self.cancel_model_downloads_button)
        manage_buttons.addStretch(1)
        manage_buttons.addWidget(self.delete_selected_model_button)
        # Above the list, not below it: the list is the part of the group that
        # gives way when the status line, progress bar and queue line appear
        # below it, so nothing clickable may sit under it. The buttons stay
        # where they are in every state, and only the list's lower edge moves.
        local_models_layout.insertLayout(
            local_models_layout.indexOf(self.local_models_list), manage_buttons
        )

        self.local_models_action_label = CollapsingStatusLabel("")
        make_label_selectable(self.local_models_action_label)
        self.local_models_action_label.setWordWrap(True)
        local_models_layout.addWidget(self.local_models_action_label)

        self.local_model_download_progress_bar = QtWidgets.QProgressBar()
        self.local_model_download_progress_bar.setRange(0, 100)
        self.local_model_download_progress_bar.setTextVisible(True)
        self.local_model_download_progress_bar.setAlignment(QtCore.Qt.AlignCenter)
        # The hint size, as a font rather than a stylesheet pixel size, so it
        # grows with the system text size like the rest (see `hint_font`).
        self.local_model_download_progress_bar.setFont(hint_font())
        # Pinned, so the digit count of the percentage ("9%" to "100%") cannot
        # resize it -- but measured from the font rather than written as a
        # constant: Windows' "Text size" raises the application font without
        # the DPI, and a pixel constant would then clip the text it exists to
        # show.
        self.local_model_download_progress_bar.setFixedHeight(
            self.local_model_download_progress_bar.fontMetrics().height()
            + _DOWNLOAD_PROGRESS_BAR_PADDING_PX
        )
        self.local_model_download_progress_bar.setStyleSheet(
            _DOWNLOAD_PROGRESS_BAR_STYLESHEET
        )
        self.local_model_download_progress_bar.setVisible(False)
        local_models_layout.addWidget(self.local_model_download_progress_bar)

        # What the queue will start next. A row reading "Queued, 2 of 3" says
        # where a model stands in the line; while the user is watching this
        # area it does not say what the line is. Elided rather than wrapped, so
        # a long model name cannot make it grow.
        self.local_model_download_queue_label = ElidingLabel()
        self._style_note_label(self.local_model_download_queue_label)
        self.local_model_download_queue_label.setVisible(False)
        local_models_layout.addWidget(self.local_model_download_queue_label)
        self._show_local_model_unverified_state(
            "Open this tab to verify local model availability in the background."
        )

        # The group is no taller than its content (`ContentCappedGroupBox`) and
        # the list is what gives way below that. The stretch-0 spacer is
        # needed: without it the page's spare height, once the group is at its
        # cap, went to the groups above it, which spread by up to 47 px and
        # moved back when a download's status lines appeared.
        layout.addWidget(self.local_models_box, 1)
        layout.addStretch(0)
        # "Models": this tab downloads and deletes them. "Local" read as the
        # place to choose one, which is the Transcription tab.
        self._local_tab_index = self.tabs.addTab(tab, "Models")

        # The controller downloads models on its own (preload after a save, or
        # lazily on first use) without going through this tab's queue, so the
        # list has to be told to look. Polling is tied to the tab actually being
        # in front: a timer that runs for the dialog's whole lifetime keeps
        # firing on every dialog anything ever creates, which is both wasted
        # work and a way to have background refreshes outlive their usefulness.
        self._preload_download_seen: str | None = self._preload_downloading_model()
        self._preload_download_watch_timer = QtCore.QTimer(self)
        self._preload_download_watch_timer.setInterval(1000)
        self._preload_download_watch_timer.timeout.connect(
            self._poll_preload_download_state
        )
        self.tabs.currentChanged.connect(self._sync_preload_download_watch)
        self._sync_preload_download_watch(self.tabs.currentIndex())

    def _sync_preload_download_watch(self, index: int) -> None:
        timer = getattr(self, "_preload_download_watch_timer", None)
        if timer is None:
            return
        if index == self._local_tab_index:
            self._preload_download_seen = self._preload_downloading_model()
            timer.start()
        else:
            timer.stop()

    def _poll_preload_download_state(self) -> None:
        current = self._preload_downloading_model()
        changed = current != self._preload_download_seen
        self._preload_download_seen = current
        if not hasattr(self, "local_models_list"):
            return
        if changed:
            self._refresh_local_models_list()
            self._update_local_model_actions()
        # The bar has to be driven from here as well, not only from this tab's
        # own queue: a download the controller started is the same download to
        # the user, and without this its progress branch is unreachable.
        if self._local_model_download_is_running():
            return
        if current:
            self._refresh_local_model_download_progress()
        else:
            # Not gated on `changed`: leaving and re-entering the tab re-seeds
            # the seen value, so a gated hide could never fire and the bar stayed
            # frozen at the last percentage forever.
            self._hide_local_model_download_progress()

    def _hide_local_model_download_progress(self) -> None:
        # Track the state rather than asking the widget: Qt reports
        # isVisible() False for any child of a hidden dialog, and this dialog
        # persists hidden for the app lifetime, so a download that ends while
        # Settings is closed would never get its bar hidden.
        if not getattr(self, "_local_model_download_bar_shown", False):
            return
        self._local_model_download_bar_shown = False
        self._show_download_widgets(False)
        self._set_download_queue_line([])
        self._local_model_download_speed_tracker.reset()
        # Clear the stale "Downloading ... 27% ... measuring speed" line too;
        # hiding only the bar left it on screen indefinitely.
        if hasattr(self, "local_models_action_label"):
            self.local_models_action_label.setStyleSheet("color: #555;")
            self.local_models_action_label.setText("")

    def _local_model_cache_key(self, model_dir: str | None = None) -> str:
        return str(model_dir or "").strip()

    def _prime_local_model_views_from_session_cache(self) -> bool:
        started_at = time.perf_counter()
        cache_key = self._local_model_cache_key(self.model_dir_edit.text())
        if cache_key not in _LOCAL_MODEL_SCAN_SESSION_CACHE:
            return False
        cached = list(_LOCAL_MODEL_SCAN_SESSION_CACHE.get(cache_key, []))
        self._cached_local_models = cached
        self._cached_local_models_dir = cache_key
        self._cached_local_models_available = True
        self._apply_local_model_scan_result(cached)
        if cache_key in _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS:
            self._local_model_auto_refreshed_dirs.add(cache_key)
        else:
            self._local_model_inventory_loaded_from_cache_dirs.add(cache_key)
            self._set_local_model_scan_status(
                "Showing the last known local models while disk state is verified in the background."
            )
        self._log_settings_timing(
            "local_inventory_session_cache",
            started_at,
            model_dir=cache_key or "default",
            model_count=len(cached),
        )
        return True

    def _prime_local_model_views_from_persistent_cache(self) -> bool:
        started_at = time.perf_counter()
        if self._local_model_inventory_store is None:
            return False
        cache_key = self._local_model_cache_key(self.model_dir_edit.text())
        cached = self._local_model_inventory_store.load_cached_models(cache_key)
        if cached is None:
            return False
        _LOCAL_MODEL_SCAN_SESSION_CACHE[cache_key] = list(cached)
        self._cached_local_models = list(cached)
        self._cached_local_models_dir = cache_key
        self._cached_local_models_available = True
        self._apply_local_model_scan_result(cached)
        self._local_model_inventory_loaded_from_cache_dirs.add(cache_key)
        self._set_local_model_scan_status(
            "Showing the last known local models while disk state is verified in the background."
        )
        self._log_settings_timing(
            "local_inventory_persistent_cache",
            started_at,
            model_dir=cache_key or "default",
            model_count=len(cached),
        )
        return True

    def _prime_local_model_views_from_available_cache(self) -> bool:
        if self._prime_local_model_views_from_session_cache():
            return True
        return self._prime_local_model_views_from_persistent_cache()

    def _schedule_deferred_local_model_refresh(
        self,
        *,
        delay_ms: int = 0,
        force: bool = True,
    ) -> None:
        self._deferred_local_model_refresh_pending = True
        self._deferred_local_model_refresh_force = (
            self._deferred_local_model_refresh_force or force
        )
        self._deferred_local_model_refresh_timer.start(max(0, int(delay_ms)))

    def _run_deferred_local_model_refresh(self) -> None:
        started_at = time.perf_counter()
        if not self._deferred_local_model_refresh_pending:
            return
        self._deferred_local_model_refresh_pending = False
        force = self._deferred_local_model_refresh_force
        self._deferred_local_model_refresh_force = False
        if not self._inventory_tab_is_visible():
            return
        model_dir = self._local_model_cache_key(self.model_dir_edit.text())
        if force and model_dir in self._local_model_auto_refresh_requested_dirs:
            return
        if force:
            self._local_model_auto_refresh_requested_dirs.add(model_dir)
        self._request_local_model_scan(force=force)
        self._log_settings_timing(
            "local_inventory_refresh_deferred",
            started_at,
            model_dir=model_dir or "default",
            force=force,
        )

    def _refresh_model_combo(
        self,
        selected: str | None = None,
        cached: list[str] | None = None,
    ) -> None:
        """Rebuild model combo: downloaded models on top, separator, rest below."""
        cached_set = set(self._known_cached_models(cached))

        current_data = selected or str(self.model_combo.currentData() or "")

        self.model_combo.blockSignals(True)
        self.model_combo.clear()

        # In Streaming only the models that can stream, plus the current one
        # (`_local_model_offered`).
        offered = [
            m for m in VALID_MODEL_SIZES if self._local_model_offered(m, current_data)
        ]
        downloaded = [m for m in offered if m in cached_set]
        not_downloaded = [m for m in offered if m not in cached_set]

        for value in downloaded:
            label = self._model_label(value)
            self.model_combo.addItem(f"\u2713 {label}", value)

        if downloaded and not_downloaded:
            self.model_combo.insertSeparator(self.model_combo.count())

        for value in not_downloaded:
            label = self._model_label(value)
            self.model_combo.addItem(f"   {label}", value)
        mark_default_choice(self.model_combo, DEFAULT_MODEL_SIZE)

        if current_data:
            idx = self.model_combo.findData(current_data)
            if idx >= 0:
                self.model_combo.setCurrentIndex(idx)

        self.model_combo.blockSignals(False)

    def _refresh_local_models_label(self, cached: list[str] | None = None) -> None:
        """Name the downloaded models in one plain sentence.

        It used to be rich text with "tag badges", but Qt's rich-text engine
        supports neither `border-radius` nor `padding` on a span, so the badges
        rendered as bare settings ids run together ("tinyparakeet-tdt-0.6b-v3").
        The names are the ones the list rows show.
        """
        cached = self._known_cached_models(cached)

        if cached:
            names = ", ".join(local_model_short_label(name) for name in cached)
            self.local_models_label.setTextFormat(QtCore.Qt.PlainText)
            self.local_models_label.setText(
                f"Downloaded ({len(cached)} of {len(VALID_MODEL_SIZES)}): {names}"
            )
            self.local_models_label.setStyleSheet("color: #1b5e20;")
        else:
            self.local_models_label.setTextFormat(QtCore.Qt.PlainText)
            self.local_models_label.setText(
                "No local models found. Download models below or let the app fetch one on first use.\n"
                f"See {DOC_MODELS_PATH} if downloads are blocked."
            )
            self.local_models_label.setStyleSheet("color: #b71c1c;")

    def _refresh_local_models_list(self, cached: list[str] | None = None) -> None:
        if not hasattr(self, "local_models_list"):
            return
        cached = self._known_cached_models(cached)

        selected = {
            str(item.data(QtCore.Qt.UserRole) or "")
            for item in self.local_models_list.selectedItems()
        }
        current_item = self.local_models_list.currentItem()
        current_model = (
            str(current_item.data(QtCore.Qt.UserRole) or "")
            if current_item is not None
            else ""
        )
        scroll_value = self.local_models_list.verticalScrollBar().value()
        cached_set = set(cached)
        with self._local_model_download_lock:
            cached_set.update(self._local_model_download_completed_names)

        restored_current_item: QtWidgets.QListWidgetItem | None = None
        self.local_models_list.setUpdatesEnabled(False)
        self.local_models_list.blockSignals(True)
        try:
            self.local_models_list.clear()
            queue_positions = self._local_model_download_queue_positions()
            queue_length = len(queue_positions)
            for model_name in VALID_MODEL_SIZES:
                download_state = self._local_model_download_state(model_name)
                if download_state == "active":
                    status = "Downloading"
                elif download_state == "queued":
                    position = queue_positions.get(model_name)
                    # A single waiting model needs no place number; with several
                    # of them the number is the whole point.
                    status = (
                        f"Queued, {position} of {queue_length}"
                        if position is not None and queue_length > 1
                        else "Queued"
                    )
                else:
                    status = (
                        "Downloaded" if model_name in cached_set else "Not downloaded"
                    )
                unavailable = local_runtime_support.unavailable_reason(model_name)
                if unavailable:
                    status = f"{status}, cannot run on this PC"
                # One rule for every ONNX runtime, read from the two shared
                # tables. A branch per runtime family left the onnx-asr rows
                # without "batch only", so they read like models that stream.
                runtime = LOCAL_ONNX_MODEL_RUNTIME_LABELS.get(model_name)
                if runtime:
                    modes = (
                        "batch and true streaming"
                        if supports_streaming("local", model_name)
                        else "batch only"
                    )
                    status = f"{status}, {runtime}, {modes}"
                row_text = f"{self._model_label(model_name)} - {status}"
                item = QtWidgets.QListWidgetItem(row_text)
                # The list elides a row wider than its viewport, and the end
                # of the row is the part that says what the model can do: at
                # the dialog's default width the two longest rows lose it.
                item.setToolTip(
                    f"{row_text}\n{unavailable}" if unavailable else row_text
                )
                item.setData(QtCore.Qt.UserRole, model_name)
                item.setData(QtCore.Qt.UserRole + 1, model_name in cached_set)
                self._apply_compact_list_item_size(self.local_models_list, item)
                if model_name in cached_set:
                    item.setBackground(QtGui.QColor("#e8f5e9"))
                    item.setForeground(QtGui.QColor("#1b5e20"))
                elif download_state == "active":
                    item.setBackground(QtGui.QColor("#e3f2fd"))
                    item.setForeground(QtGui.QColor("#0d47a1"))
                elif download_state == "queued":
                    item.setBackground(QtGui.QColor("#fff8e1"))
                    item.setForeground(QtGui.QColor("#8d6e00"))
                self.local_models_list.addItem(item)
                if model_name in selected:
                    item.setSelected(True)
                if model_name == current_model:
                    restored_current_item = item
            # Retired models still on disk come last: never downloaded, never
            # picked anywhere else, Delete is their only action. They read as
            # "downloaded" to the action logic (so Download never queues
            # them), which is exactly what a folder on disk is.
            for model_name in self._retired_models_on_disk:
                row_text = (
                    f"{local_model_short_label(model_name)} - No longer offered, "
                    "still on disk (Delete frees the space)"
                )
                item = QtWidgets.QListWidgetItem(row_text)
                item.setToolTip(row_text)
                item.setData(QtCore.Qt.UserRole, model_name)
                item.setData(QtCore.Qt.UserRole + 1, True)
                self._apply_compact_list_item_size(self.local_models_list, item)
                item.setBackground(QtGui.QColor("#eeeeee"))
                item.setForeground(QtGui.QColor("#616161"))
                self.local_models_list.addItem(item)
                if model_name in selected:
                    item.setSelected(True)
                if model_name == current_model:
                    restored_current_item = item
        finally:
            self.local_models_list.blockSignals(False)
            self.local_models_list.setUpdatesEnabled(True)

        if restored_current_item is not None:
            self.local_models_list.setCurrentItem(
                restored_current_item,
                QtCore.QItemSelectionModel.NoUpdate,
            )
        restore_vertical_scrollbar(self.local_models_list, scroll_value)

        # The list expands up to all its rows and is the part of the page that
        # gives way: when the download area appears below it, or the page is
        # short, it shrinks to a minimum of `_LOCAL_LIST_MIN_ROWS` rows and
        # scrolls inside itself, so the page itself only scrolls (and narrows
        # for its scroll bar) when even that does not fit. Both bounds follow
        # the roster, which may be shorter than the minimum.
        rows = self.local_models_list.count()
        self.local_models_list.setMinimumHeight(
            self._minimum_list_height_for_rows(
                self.local_models_list, min(rows, _LOCAL_LIST_MIN_ROWS)
            )
        )
        self.local_models_list.setMaximumHeight(
            self._minimum_list_height_for_rows(self.local_models_list, rows)
        )
        self._update_local_model_actions()

    def _refresh_local_model_views(self, *, force: bool = True) -> None:
        if force:
            self._mark_local_model_refresh_stale()
        self._request_local_model_scan(force=force)

    def _known_cached_models(self, cached: list[str] | None = None) -> list[str]:
        if cached is not None:
            return list(cached)
        current_dir = (
            self.model_dir_edit.text().strip()
            if hasattr(self, "model_dir_edit")
            else ""
        )
        if (
            self._cached_local_models_available
            and current_dir == self._cached_local_models_dir
        ):
            return [
                name
                for name in self._cached_local_models
                if name not in RETIRED_LOCAL_MODEL_REPOS
            ]
        return []

    def _set_local_model_scan_status(self, text: str, color: str = "#555") -> None:
        if not hasattr(self, "local_models_scan_status_label"):
            return
        self.local_models_scan_status_label.setText(text)
        self.local_models_scan_status_label.setFont(hint_font())
        self.local_models_scan_status_label.setStyleSheet(
            f"color: {color}; padding: 0 0 4px 0;"
        )

    def _show_local_model_unverified_state(self, status_text: str) -> None:
        started_at = time.perf_counter()
        if hasattr(self, "local_models_label"):
            self.local_models_label.setTextFormat(QtCore.Qt.PlainText)
            self.local_models_label.setText(
                "Local model inventory has not been verified yet.\n"
                "Models are shown as unavailable until the background check finishes."
            )
            self.local_models_label.setStyleSheet("color: #555;")
        if hasattr(self, "local_models_list"):
            # Whatever the last scan found belongs to a folder that may no
            # longer be the one the Model Dir names; the retired rows (Delete is
            # their whole purpose) come back with the next verified scan.
            self._retired_models_on_disk = []
            self._refresh_local_models_list([])
            self.local_models_list.setEnabled(True)
        if hasattr(self, "benchmark_models_list"):
            self._refresh_benchmark_model_list([])
            self.benchmark_models_list.setEnabled(True)
        if hasattr(self, "model_combo"):
            self._refresh_model_combo(cached=[])
        if hasattr(self, "refresh_local_models_button"):
            self.refresh_local_models_button.setEnabled(
                not self._local_model_download_is_running()
            )
        self._set_local_model_scan_status(status_text)
        self._update_language_availability()
        self._update_local_model_actions()
        self._update_benchmark_actions()
        self._log_settings_timing("local_inventory_render_unverified", started_at)

    def _set_local_model_scan_loading(self, *, preserve_current: bool = False) -> None:
        if hasattr(self, "local_models_label"):
            if preserve_current:
                self._set_local_model_scan_status(
                    "Showing the last known local models while the cache is verified in the background."
                )
            else:
                self._show_local_model_unverified_state(
                    "Checking local model availability in the background."
                )

    def _apply_local_model_scan_result(self, scanned: list[str]) -> None:
        started_at = time.perf_counter()
        # The scan lists the models that can run and, after them, the retired
        # ones whose folder is still on disk. Only the first kind is
        # "downloaded" anywhere (the label's count, the pickers, a missing
        # model); the second only gets rows that can be deleted.
        cached = [name for name in scanned if name not in RETIRED_LOCAL_MODEL_REPOS]
        self._retired_models_on_disk = [
            name for name in scanned if name in RETIRED_LOCAL_MODEL_REPOS
        ]
        with self._local_model_download_lock:
            self._local_model_download_completed_names.difference_update(cached)
        self._refresh_local_models_label(cached)
        self._refresh_local_models_list(cached)
        self._refresh_model_combo(cached=cached)
        self._refresh_benchmark_model_list(cached)
        self._set_local_model_scan_status("")
        self.local_models_list.setEnabled(True)
        self.benchmark_models_list.setEnabled(True)
        self.refresh_local_models_button.setEnabled(
            not self._local_model_download_is_running()
        )
        self._update_language_availability()
        self._update_local_model_actions()
        self._update_benchmark_actions()
        self._log_settings_timing(
            "local_inventory_render",
            started_at,
            model_count=len(cached),
        )

    def _inventory_tab_is_visible(self) -> bool:
        current_index = self.tabs.currentIndex() if hasattr(self, "tabs") else -1
        return current_index in {
            index
            for index in (self._local_tab_index, self._benchmark_tab_index)
            if index is not None
        }

    def _mark_local_model_refresh_stale(self, model_dir: str | None = None) -> None:
        cache_key = self._local_model_cache_key(
            self.model_dir_edit.text() if model_dir is None else model_dir
        )
        self._local_model_auto_refresh_requested_dirs.discard(cache_key)
        self._local_model_auto_refreshed_dirs.discard(cache_key)
        self._local_model_inventory_loaded_from_cache_dirs.discard(cache_key)
        _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.discard(cache_key)

    def _schedule_local_model_auto_refresh(
        self,
        *,
        delay_ms: int,
    ) -> None:
        if not self._inventory_tab_is_visible():
            return
        cache_key = self._local_model_cache_key(self.model_dir_edit.text())
        if (
            cache_key in self._local_model_auto_refreshed_dirs
            or cache_key in self._local_model_auto_refresh_requested_dirs
        ):
            return
        preserve_current = (
            self._cached_local_models_available
            and cache_key == self._cached_local_models_dir
        )
        if delay_ms <= 0:
            self._set_local_model_scan_loading(preserve_current=preserve_current)
        elif preserve_current:
            self._set_local_model_scan_status(
                "Showing the last known local models while the cache is verified in the background."
            )
        self._schedule_deferred_local_model_refresh(delay_ms=delay_ms, force=True)

    def _request_local_model_scan(self, *, force: bool = False) -> None:
        if getattr(self, "_shutdown_started", False):
            # Reached through `shutdown()`'s own `sendPostedEvents`: a
            # finished download refreshes the inventory, and the scan that
            # asked for started a worker thread and a child process from
            # `aboutToQuit`, with nothing left to join either.
            return
        request_started_at = time.perf_counter()
        model_dir = (
            self.model_dir_edit.text().strip()
            if hasattr(self, "model_dir_edit")
            else ""
        )
        if (
            not force
            and self._active_local_model_scan_thread is None
            and self._cached_local_models_available
            and model_dir == self._cached_local_models_dir
        ):
            self._apply_local_model_scan_result(self._cached_local_models)
            self._log_settings_timing(
                "local_inventory_scan_skipped_cached",
                request_started_at,
                model_dir=model_dir or "default",
            )
            return

        preserve_current = (
            self._cached_local_models_available
            and model_dir == self._cached_local_models_dir
        )
        self._set_local_model_scan_loading(preserve_current=preserve_current)
        if self._active_local_model_scan_thread is not None:
            self._local_model_scan_pending = True
            return

        self._local_model_scan_token += 1
        token = self._local_model_scan_token
        self._local_model_scan_started_at_by_token[token] = time.perf_counter()
        self._log_settings_timing(
            "local_inventory_scan_start",
            request_started_at,
            model_dir=model_dir or "default",
            force=force,
            preserve_current=preserve_current,
        )

        # A scan can finish after the dialog is disposed. Dropping the last
        # reference to its Qt objects on this worker can deadlock the GUI.
        reporter = GuiThreadReporter(self)

        def _run() -> None:
            try:
                cached = _facade()._scan_cached_models(model_dir)
            except Exception:
                cached = None
            reporter.post("_on_local_model_scan_finished", token, model_dir, cached)

        self._active_local_model_scan_thread = threading.Thread(
            target=_run,
            name="stt_app_local_model_scan",
            daemon=True,
        )
        # `Thread.start()` can raise `RuntimeError` when the interpreter
        # cannot create another thread. The busy marker is already set at
        # that point, and nothing clears it but the completion signal that
        # will never arrive -- so the dialog stays busy for the rest of the
        # session: the control stays disabled and `reload_from_store` is
        # deferred forever, silently.
        try:
            self._active_local_model_scan_thread.start()
        except _THREAD_START_ERRORS as exc:
            self._active_local_model_scan_thread = None
            # Route through the completion slot rather than repeating half of
            # it. It owns three things this arm was leaving behind: the
            # `_local_model_scan_started_at_by_token` entry (leaked for the
            # process lifetime), the requested-dir marker, and a queued rescan.
            # A non-list payload is its own "did not finish" branch, which also
            # clears the "Checking local model availability in the background."
            # line this arm left standing over a scan that never began.
            self._on_local_model_scan_finished(token, model_dir, None)
            # The scan's own status line, not `_set_local_models_action_text`:
            # that label belongs to the download, and a download whose thread
            # also failed to start finishes by refreshing the inventory -- so
            # the scan's message landed on top of it and a user who had pressed
            # Download was told a model scan had failed.
            self._set_local_model_scan_status(
                f"Could not start the model scan: {exc}", "#b71c1c"
            )
            self._update_local_model_actions()

    @QtCore.Slot(int, str, object)
    def _on_local_model_scan_finished(
        self,
        token: int,
        model_dir: str,
        payload: object,
    ) -> None:
        if token != self._local_model_scan_token:
            return

        scan_started_at = self._local_model_scan_started_at_by_token.pop(token, None)
        if scan_started_at is not None:
            model_count = len(payload) if isinstance(payload, list) else 0
            self._log_settings_timing(
                "local_inventory_scan_finish",
                scan_started_at,
                model_dir=model_dir or "default",
                success=isinstance(payload, list),
                model_count=model_count,
            )

        self._active_local_model_scan_thread = None
        self._local_model_auto_refresh_requested_dirs.discard(model_dir)
        if not isinstance(payload, list):
            self._set_local_model_scan_status(
                "Local model verification did not finish. Showing cached inventory.",
                "#b26a00",
            )
            if self._local_model_scan_pending:
                self._local_model_scan_pending = False
                self._request_local_model_scan(force=True)
            return

        self._local_model_auto_refreshed_dirs.add(model_dir)
        cached = [value for value in payload if isinstance(value, str)]
        _LOCAL_MODEL_SCAN_SESSION_CACHE[model_dir] = list(cached)
        _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.add(model_dir)
        self._cached_local_models = cached
        self._cached_local_models_dir = model_dir
        self._cached_local_models_available = True
        if self._local_model_inventory_store is not None:
            try:
                self._local_model_inventory_store.save_cached_models(model_dir, cached)
            except Exception:
                pass

        current_dir = (
            self.model_dir_edit.text().strip()
            if hasattr(self, "model_dir_edit")
            else ""
        )
        if current_dir == model_dir:
            self._apply_local_model_scan_result(cached)

        if self._local_model_scan_pending:
            self._local_model_scan_pending = False
            self._request_local_model_scan(force=True)

    def _selected_downloadable_model_names(self) -> list[str]:
        if not hasattr(self, "local_models_list"):
            return []
        return [
            str(item.data(QtCore.Qt.UserRole) or "").strip()
            for item in self.local_models_list.selectedItems()
            if str(item.data(QtCore.Qt.UserRole) or "").strip()
        ]

    def _discard_queued_downloads_locked(self) -> None:
        """Drop every still-queued entry and the interest it registered.

        Interest is claimed at enqueue so the preload path leaves a queued
        model's partial files alone. Every path that abandons the queue has to
        give that claim back, or `has_explicit_interest` stays true for the rest
        of the process and those partials are never cleaned up again. Callers
        hold `_local_model_download_lock`.
        """
        coordinator = model_download_coordinator()
        for queued_name, queued_dir in self._local_model_download_queue:
            coordinator.drop_explicit_interest(queued_name, queued_dir)
        self._local_model_download_queue.clear()

    def _local_model_download_snapshot(
        self,
    ) -> tuple[tuple[str, str] | None, list[tuple[str, str]], bool]:
        with self._local_model_download_lock:
            # `claimed` (popped, waiting for the slot) is deliberately folded
            # in for the list, the pending set and the duplicate check, which
            # all need to see it. The progress bar uses
            # `_local_model_download_active`, which has a worker.
            return (
                self._local_model_download_active
                # getattr: this mixin's attributes live on the composed dialog,
                # and the visibility tests drive it with a light stub.
                or getattr(self, "_local_model_download_claimed", None),
                list(self._local_model_download_queue),
                self._local_model_download_worker_running,
            )

    def _local_model_download_is_running(self) -> bool:
        _active, _queued, running = self._local_model_download_snapshot()
        return running

    def _preload_downloading_model(self) -> str | None:
        """Model the controller's preload is downloading into *this* Model Dir.

        A download filling a different directory does not satisfy the one this
        tab is configured for, so it must not suppress it either.
        """
        getter = getattr(self._controller, "preload_downloading_model", None)
        if not callable(getter):
            return None
        try:
            answer = getter()
        except Exception:
            return None
        if not isinstance(answer, tuple) or len(answer) != 2:
            return None
        name, model_dir = answer
        # Test doubles hand back stand-ins rather than a name; only a real
        # string can match a model in the list.
        if not isinstance(name, str) or not name:
            return None
        if not isinstance(model_dir, str):
            return None
        if self._local_model_cache_key(model_dir) != self._local_model_cache_key(
            self.model_dir_edit.text() if hasattr(self, "model_dir_edit") else ""
        ):
            return None
        return name

    def _local_model_download_state(self, model_name: str) -> str:
        active, queued, _running = self._local_model_download_snapshot()
        if active is not None and active[0] == model_name:
            return "active"
        if any(name == model_name for name, _model_dir in queued):
            return "queued"
        # A download the controller started for the selected model is just as
        # real as one from this tab; listing it as "Not downloaded" while bytes
        # arrive is what made two downloads race for the same link.
        if self._preload_downloading_model() == model_name:
            return "active"
        return ""

    def _local_model_download_queue_positions(self) -> dict[str, int]:
        """1-based place in line for each model waiting for the download slot.

        Only one model downloads at a time, so several rows reading just
        "Queued" left the order — and therefore which one starts next —
        invisible.
        """
        _active, queued, _running = self._local_model_download_snapshot()
        positions: dict[str, int] = {}
        for index, (name, _model_dir) in enumerate(queued, start=1):
            positions.setdefault(name, index)
        return positions

    def _local_model_download_pending_names(self) -> set[str]:
        active, queued, _running = self._local_model_download_snapshot()
        pending = {name for name, _model_dir in queued}
        if active is not None:
            pending.add(active[0])
        # Treat a controller-side preload download as pending too, so this tab
        # neither offers to start a second copy of it nor reports it missing.
        preloading = self._preload_downloading_model()
        if preloading:
            pending.add(preloading)
        return pending

    def _keep_current_model_row_in_the_page(self, current, _previous) -> None:
        """Scroll the page to the current row when the list is taller than the
        page shows. The list scrolls its own rows into its own viewport, but a
        short page cuts the list itself off, and arrow keys then moved the
        selection out of sight."""
        page = self.tabs.widget(self._local_tab_index or 0)
        if current is None or not isinstance(page, QtWidgets.QScrollArea):
            return
        listing = self.local_models_list
        row = listing.visualItemRect(current)
        top = listing.viewport().mapTo(page.widget(), row.topLeft())
        page.ensureVisible(
            top.x(), top.y() + row.height() // 2, 0, row.height() // 2 + 4
        )

    def _update_local_model_actions(self) -> None:
        if not hasattr(self, "download_selected_models_button"):
            return

        busy = self._local_model_download_is_running()
        pending = self._local_model_download_pending_names()
        with self._local_model_download_lock:
            completed = set(self._local_model_download_completed_names)
        pending.update(completed)

        # Determine missing and downloaded from selection
        missing: list[str] = []
        selected_downloaded: list[str] = []
        if hasattr(self, "local_models_list"):
            for item in self.local_models_list.selectedItems():
                name = str(item.data(QtCore.Qt.UserRole) or "")
                if bool(item.data(QtCore.Qt.UserRole + 1)):
                    selected_downloaded.append(name)
                elif name not in pending:
                    missing.append(name)

        # Any missing models at all (for "Download All Missing")?
        any_missing = False
        if hasattr(self, "local_models_list"):
            for index in range(self.local_models_list.count()):
                item = self.local_models_list.item(index)
                name = str(item.data(QtCore.Qt.UserRole) or "")
                if not bool(item.data(QtCore.Qt.UserRole + 1)) and name not in pending:
                    any_missing = True
                    break

        self.local_models_list.setEnabled(True)
        self.refresh_local_models_button.setEnabled(not busy)
        self.delete_selected_model_button.setEnabled(
            (not busy) and bool(selected_downloaded)
        )
        self.download_selected_models_button.setEnabled(bool(missing))
        self.download_all_missing_models_button.setEnabled(any_missing)
        self.cancel_model_downloads_button.setEnabled(busy)
        self.model_dir_edit.setEnabled(not busy)
        self.model_dir_browse.setEnabled(not busy)

    def _download_selected_local_models(self) -> None:
        selected = self._selected_downloadable_model_names()
        if not selected:
            return
        missing = self._missing_downloadable_models(selected)
        if not missing:
            unavailable = next(
                (
                    reason
                    for name in selected
                    if (reason := local_runtime_support.unavailable_reason(name))
                ),
                None,
            )
            self.local_models_action_label.setStyleSheet(
                "color: #b71c1c;" if unavailable else "color: #555;"
            )
            self.local_models_action_label.setText(
                unavailable or "All selected models are already downloaded or queued."
            )
            return
        self._start_local_model_download(missing)

    def _download_all_missing_local_models(self) -> None:
        missing = self._missing_downloadable_models()
        if not missing:
            self.local_models_action_label.setStyleSheet("color: #555;")
            self.local_models_action_label.setText(
                "All available local models are already downloaded or queued."
            )
            return
        # One click queues every model the list offers -- tens of gigabytes on
        # a fresh install -- so it says how much before it starts. Decimal
        # gigabytes, the unit `MODEL_ESTIMATED_SIZE_MB` is written in.
        total_gb = sum(MODEL_ESTIMATED_SIZE_MB.get(name, 0) for name in missing) / 1000
        count = len(missing)
        answer = QtWidgets.QMessageBox.question(
            self,
            "Download all missing models",
            f"Download {count} model{'s' if count != 1 else ''}, about "
            f"{total_gb:.1f} GB in total?\n\nThey download one at a time, and "
            "Cancel Downloads stops them at any point.",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return
        self._start_local_model_download(missing)

    def _missing_downloadable_models(
        self,
        names: list[str] | None = None,
    ) -> list[str]:
        wanted = set(
            names
            or [
                str(self.local_models_list.item(index).data(QtCore.Qt.UserRole) or "")
                for index in range(self.local_models_list.count())
            ]
        )
        pending = self._local_model_download_pending_names()
        with self._local_model_download_lock:
            pending.update(self._local_model_download_completed_names)
        missing: list[str] = []
        for index in range(self.local_models_list.count()):
            item = self.local_models_list.item(index)
            model_name = str(item.data(QtCore.Qt.UserRole) or "")
            if model_name not in wanted:
                continue
            # A model this environment cannot run is not missing, it is not
            # wanted: "Download all missing" would otherwise queue the whole
            # Whisper family, several gigabytes, for nothing.
            if local_runtime_support.unavailable_reason(model_name):
                continue
            if (
                not bool(item.data(QtCore.Qt.UserRole + 1))
                and model_name not in pending
            ):
                missing.append(model_name)
        return missing

    def _start_local_model_download(self, model_names: list[str]) -> None:
        if not model_names or getattr(self, "_shutdown_started", False):
            # After `shutdown()` nothing may be queued: the worker it
            # cancelled carries on past a Cancel with whatever is queued
            # afterwards, and that must never be a download the quit is
            # waiting on. Today the Qt thread is inside `shutdown()`'s join
            # while that worker drains, so nothing reaches here; the guard
            # is what makes that true by construction rather than by timing.
            return

        model_dir = self.model_dir_edit.text().strip()
        start_worker = False
        added: list[str] = []
        with self._local_model_download_lock:
            pending = {name for name, _model_dir in self._local_model_download_queue}
            if self._local_model_download_active is not None:
                pending.add(self._local_model_download_active[0])
            claimed = getattr(self, "_local_model_download_claimed", None)
            if claimed is not None:
                pending.add(claimed[0])
            pending.update(self._local_model_download_completed_names)
            for model_name in model_names:
                if model_name in pending:
                    continue
                self._local_model_download_queue.append((model_name, model_dir))
                # Claim interest now, not when this entry reaches the slot: the
                # preload path deletes partial files on cancel, and a queued
                # user request is going to resume from them.
                model_download_coordinator().register_explicit_interest(
                    model_name, model_dir
                )
                pending.add(model_name)
                added.append(model_name)
            if added and not self._local_model_download_worker_running:
                self._local_model_download_worker_running = True
                self._local_model_download_worker_token += 1
                worker_token = self._local_model_download_worker_token
                self._local_model_download_cancel_event.clear()
                start_worker = True

        if not added:
            self.local_models_action_label.setStyleSheet("color: #555;")
            self.local_models_action_label.setText(
                "The selected models are already downloaded or queued."
            )
            self._update_local_model_actions()
            return

        self.local_models_action_label.setStyleSheet("color: #555;")
        self.local_models_action_label.setText(
            f"Queued for download: {', '.join(added)}"
        )
        self._refresh_local_models_list()
        self._update_local_model_actions()
        self._local_model_download_progress_timer.start()

        if not start_worker:
            self._refresh_local_model_download_progress()
            return

        thread = threading.Thread(
            target=lambda: self._run_local_model_download_queue(worker_token),
            name="stt_app_local_model_download",
            daemon=True,
        )
        self._active_local_model_download_thread = thread
        # `Thread.start()` can raise `RuntimeError` when the interpreter
        # cannot create another thread. The busy marker is already set at
        # that point, and nothing clears it but the completion signal that
        # will never arrive -- so the dialog stays busy for the rest of the
        # session: the control stays disabled and `reload_from_store` is
        # deferred forever, silently.
        try:
            thread.start()
        except _THREAD_START_ERRORS as exc:
            self._active_local_model_download_thread = None
            # The same teardown the queue's own crash arm performs, then its
            # completion slot for the label, the timer and the progress bar --
            # clearing `_worker_running` first is what gets that slot past its
            # "still running" guard.
            with self._local_model_download_lock:
                self._discard_queued_downloads_locked()
                # Drain-scoped, and only `_consume_cancel_locked` empties it:
                # left behind, the next drain's first Cancel reported this
                # drain's removed models as its own.
                self._local_model_download_removed_by_cancel.clear()
                self._local_model_download_active = None
                self._local_model_download_claimed = None
                self._local_model_download_worker_running = False
            self._on_local_model_download_finished(
                worker_token, False, f"Could not start the download: {exc}"
            )
        self._update_local_model_actions()

    def _cancel_local_model_downloads(self) -> None:
        with self._local_model_download_lock:
            if not self._local_model_download_worker_running or getattr(
                self, "_shutdown_started", False
            ):
                return
            self._local_model_download_cancel_event.set()
            queued_count = len(self._local_model_download_queue)
            # Named in the drain's summary. The transient label below is
            # overwritten by that summary, which used to list only the
            # download the Cancel killed -- so a Cancel that emptied the
            # queue before the worker looked at it reported "Downloaded: "
            # in the success colour, and one that landed between two queued
            # models never mentioned the second.
            self._local_model_download_removed_by_cancel.extend(
                name for name, _model_dir in self._local_model_download_queue
            )
            self._discard_queued_downloads_locked()

        self.local_models_action_label.setStyleSheet("color: #b26a00;")
        suffix = (
            f" Removed {queued_count} queued model{'s' if queued_count != 1 else ''}."
            if queued_count
            else ""
        )
        self.local_models_action_label.setText(
            f"Canceling active model download.{suffix}"
        )
        self._update_local_model_actions()

    def _download_local_model_in_subprocess(
        self,
        model_name: str,
        model_dir: str,
    ) -> tuple[str, str, _CleanupOutcome]:
        # Claim the one process-wide download slot first. The preload path may
        # already be fetching this model because the user selected it and
        # pressed Save; starting a second worker against the same cache
        # directory is what made this queue sit at 0% forever.
        coordinator = model_download_coordinator()
        # One finally for every exit. Returning early from the cancel branch
        # used to leave `_claimed` set, which made the tab show the model as
        # downloading forever and refuse to queue it again for the rest of the
        # session.
        acquired = False
        # A flag, not a tuple the `finally` has to index. It used to be
        # `result = ("failed", ...)`, and the one place that would have
        # updated it returned the worker call directly -- so `succeeded=` was
        # a constant False. That flag has one consumer, the completion counter
        # that lets a waiter for the same model return ACQUIRE_JOINED instead
        # of downloading again, so the app's main explicit download path never
        # recorded completion and the join mechanism was dead for it.
        download_succeeded = False
        try:
            try:
                outcome = coordinator.acquire(
                    model_name,
                    model_dir,
                    explicit=True,
                    cancel_check=lambda: (
                        self._local_model_download_cancel_event.is_set()
                        or getattr(self, "_shutdown_started", False)
                    ),
                    # The enqueue already claimed it. Releasing and re-taking
                    # would leave a window at zero interest in which the preload
                    # cancel path could delete the partials this resumes from.
                    interest_already_registered=True,
                )
            except ModelDownloadCanceled:
                # Still parked in `acquire` when the Cancel arrived: this
                # entry never held the slot, so it may not touch the partial
                # files and the drain must not report a cleanup it skipped.
                return ("canceled", "", _CleanupOutcome(_CLEANUP_SKIPPED))
            if outcome == ACQUIRE_JOINED:
                # The preload path finished this exact model while we waited.
                return ("success", "", _CleanupOutcome())

            acquired = True
            with self._local_model_download_lock:
                self._local_model_download_active = (model_name, model_dir)
            result = self._run_download_worker(model_name, model_dir)
            download_succeeded = result[0] == "success"
            return result
        finally:
            with self._local_model_download_lock:
                if self._local_model_download_active == (model_name, model_dir):
                    self._local_model_download_active = None
                if self._local_model_download_claimed == (model_name, model_dir):
                    self._local_model_download_claimed = None
            if acquired:
                coordinator.release(model_name, model_dir, succeeded=download_succeeded)
            else:
                # Never held the slot, but the enqueue-time interest is ours.
                coordinator.drop_explicit_interest(model_name, model_dir)

    def _cleanup_unless_awaited(
        self,
        model_name: str,
        model_dir: str,
    ) -> _CleanupOutcome:
        """Remove the partial files, unless someone is parked to resume them.

        The mirror-image guard on the preload path checks
        `has_explicit_interest`; this direction needs `has_waiting_download`,
        because the waiter it must not rob is typically a *preload*, which
        registers implicit interest. Without it, cancelling a Local-tab
        download while a preload for the same model waits deleted the bytes
        and the preload restarted the fetch from zero.

        The kept case answers `_CLEANUP_KEPT` rather than a count of zero:
        the drain cannot tell "the disk held nothing" from "the disk was
        never read" out of a number, and it used to report both as "No
        incomplete files remained."

        What a waiter can still resume from is the ModelScope mirror's
        `*.ms-part` files. huggingface_hub stopped resuming its own
        `*.incomplete` in 1.32.0 -- it downloads to a process-unique name and
        reads no other -- so those bytes are dead whichever way this decides,
        and `remove_orphaned_hub_partials` deletes them as the next download
        starts. Keeping them here costs the disk space between the cancel and
        that download, and the guard stays because the other suffix is real.
        """
        if model_download_coordinator().has_waiting_download(model_name, model_dir):
            _logger.info(
                "local_model_download_partials_kept model=%s reason=waiter",
                model_name,
            )
            return _CleanupOutcome(_CLEANUP_KEPT)
        files, removed_bytes, left_files = _facade().cleanup_incomplete_model_download(
            model_name, model_dir
        )
        return _CleanupOutcome(_CLEANUP_RAN, files, removed_bytes, left_files)

    def _run_download_worker(
        self,
        model_name: str,
        model_dir: str,
    ) -> tuple[str, str, _CleanupOutcome]:
        cancel = self._local_model_download_cancel_event
        if self._shutdown_started or cancel.is_set():
            return "canceled", "", _CleanupOutcome(_CLEANUP_SKIPPED)
        try:
            process = _facade().start_model_download_process(model_name, model_dir)
        except Exception as exc:
            return "failed", str(exc), _CleanupOutcome()

        with self._local_model_download_lock:
            self._local_model_download_process = process
        try:
            while process.poll() is None:
                if self._shutdown_started or cancel.wait(timeout=0.1):
                    if process.poll() is not None:
                        continue  # it ended on its own meanwhile: the `else`
                    terminate_model_download_process(process)
                    release_model_download_process(process)
                    if process.poll() is None:
                        return (
                            "failed",
                            "The download worker could not be stopped.",
                            _CleanupOutcome(),
                        )
                    break
            else:
                # The worker ended on its own (this thread stops one only in
                # the loop above), so its exit code decides, not the Cancel
                # that may land while its error text is read: a failure with
                # that Cancel pressed was shown as "canceled" and its error
                # reached only the log.
                detail = model_download_process_error(process)
                if not self._shutdown_started and process.returncode != 0:
                    return (
                        "failed",
                        detail or "Download worker failed.",
                        _CleanupOutcome(),
                    )
            if process.returncode == 0:
                # A success's detail is the ModelScope host that served it.
                mirror_host = model_download_process_mirror_host(process)
                return "success", mirror_host, _CleanupOutcome()
            cleanup = (
                self._cleanup_unless_awaited(model_name, model_dir)
                if cancel.is_set()
                else _CleanupOutcome()
            )
            return "canceled", "", cleanup
        finally:
            with self._local_model_download_lock:
                if self._local_model_download_process is process:
                    self._local_model_download_process = None

    def _run_local_model_download_queue(self, worker_token: int) -> None:
        try:
            self._drive_local_model_download_queue(worker_token)
        except BaseException:
            # Without this the thread dies holding the queue: interest stays
            # registered (so the preload path never cleans up those partials
            # again), `_worker_running` stays True forever, and every later
            # Download click appends to a queue nothing will ever run while the
            # Refresh/Delete/Model-Dir controls stay disabled.
            _logger.exception("Local model download queue crashed")
            with self._local_model_download_lock:
                self._discard_queued_downloads_locked()
                # Drain-scoped, and only `_consume_cancel_locked` empties it:
                # left behind, the next drain's first Cancel reported this
                # drain's removed models as its own.
                self._local_model_download_removed_by_cancel.clear()
                self._local_model_download_active = None
                self._local_model_download_claimed = None
                self._local_model_download_worker_running = False
            _emit_background_signal(
                self,
                "local_model_download_finished",
                worker_token,
                False,
                "Download failed: the download queue stopped unexpectedly.",
            )
            raise

    def _consume_cancel_locked(self, events: list[tuple[str, str]]) -> bool:
        """Clear the cancel event and record what it removed; the caller
        holds `_local_model_download_lock`.

        Answers whether this Cancel removed queued entries. A Cancel that
        found nothing queued and nothing running did nothing the drain has to
        report (the Cancel handler already said so), and what the user queues
        afterwards is an ordinary result -- headlining it "Download canceled."
        would put a successful download in the error colour. A Cancel that
        killed the running download is reported by the "canceled" status that
        download returns, not here.
        """
        self._local_model_download_cancel_event.clear()
        removed = self._local_model_download_removed_by_cancel
        self._local_model_download_removed_by_cancel = []
        events.extend(("removed", name) for name in removed)
        self._local_model_download_active = None
        self._local_model_download_claimed = None
        return bool(removed)

    def _drive_local_model_download_queue(self, worker_token: int) -> None:
        successes: list[str] = []
        failures: list[str] = []
        # What happened, in order: ("downloaded", name), ("failed", detail),
        # ("canceled", name) for a download the Cancel killed, ("removed",
        # name) for a queued entry it discarded. A single "how much came
        # before the cancel" snapshot could describe one Cancel only; with
        # two in a drain it read a model downloaded between them as finished
        # before either.
        events: list[tuple[str, str]] = []
        canceled = False
        cleaned_files = 0
        cleaned_bytes = 0
        # What the counts above cannot carry: whether any entry read the disk
        # at all, and which models' partials were left alone and why.
        cleanups: list[tuple[str, _CleanupOutcome]] = []
        while True:
            with self._local_model_download_lock:
                if self._local_model_download_cancel_event.is_set():
                    # A Cancel clears the queue and gives its interest back
                    # under this lock, so anything queued now arrived *after*
                    # the cancel: the user pressed Download again while this
                    # worker had not yet observed the cancel. That request
                    # used to be discarded here, silently, after the tab had
                    # already said "Queued for download". Consume the cancel
                    # and carry on with the newer work.
                    canceled = self._consume_cancel_locked(events) or canceled
                if not self._local_model_download_queue:
                    self._local_model_download_active = None
                    self._local_model_download_claimed = None
                    self._local_model_download_worker_running = False
                    break
                model_name, model_dir = self._local_model_download_queue.pop(0)
                # Claimed but not yet downloading: the list, the pending set and
                # the duplicate check must still see it, or pressing Download
                # again queues the same model twice.
                self._local_model_download_claimed = (model_name, model_dir)
                queued_count = len(self._local_model_download_queue)

            # Only claim to be downloading this model once the slot is ours.
            # Publishing it while still queued behind another download made the
            # progress bar measure a directory nothing was writing to, which
            # looked exactly like the 0%-forever bug this queue was fixed for.
            if model_download_coordinator().active() is not None:
                _emit_background_signal(
                    self,
                    "local_model_download_progress",
                    worker_token,
                    f"Waiting for the current download to finish, then "
                    f"'{model_name}'. {queued_count} queued.",
                )
            else:
                _emit_background_signal(
                    self,
                    "local_model_download_progress",
                    worker_token,
                    f"Starting '{model_name}'. {queued_count} queued.",
                )
            status, detail, cleanup = self._download_local_model_in_subprocess(
                model_name, model_dir
            )
            cleaned_files += cleanup.removed_files
            cleaned_bytes += cleanup.removed_bytes
            cleanups.append((model_name, cleanup))
            if status == "success":
                successes.append(
                    f"{model_name} (from {detail})" if detail else model_name
                )
                events.append(("downloaded", model_name))
                with self._local_model_download_lock:
                    self._local_model_download_completed_names.add(model_name)
            elif status == "canceled":
                # Same rule as at the top of the loop: the cancel already
                # cleared what was queued before it, so the loop continues
                # with whatever was queued after it and exits when that is
                # nothing.
                canceled = True
                events.append(("canceled", model_name))
                with self._local_model_download_lock:
                    self._consume_cancel_locked(events)
                    if not self._local_model_download_queue:
                        self._local_model_download_worker_running = False
                        break
                _emit_background_signal(
                    self,
                    "local_model_download_progress",
                    worker_token,
                    f"'{model_name}' canceled; continuing with the models "
                    "queued afterwards.",
                )
            else:
                _logger.warning("Model download failed for %s: %s", model_name, detail)
                failures.append(f"{model_name}: {detail}")
                events.append(("failed", f"{model_name}: {detail}"))

        if canceled:
            # The Cancel is the headline whenever the drain has something of
            # its own to report about it: a download it killed, or queued
            # entries it removed (`_consume_cancel_locked` says why work that
            # merely finished before it is not one). The second trigger was
            # missing, so a Cancel that emptied the queue before the worker's
            # first iteration fell through to the success line below --
            # "Downloaded: " with no model, in green.
            _emit_background_signal(
                self,
                "local_model_download_finished",
                worker_token,
                False,
                self._canceled_drain_summary(
                    events,
                    cleaned_files,
                    cleaned_bytes,
                    cleanups=cleanups,
                ),
            )
            return

        if failures and successes:
            message = (
                f"Completed with errors. Downloaded: {', '.join(successes)}. "
                f"Failed: {' | '.join(failures)}"
            )
            _emit_background_signal(
                self,
                "local_model_download_finished",
                worker_token,
                False,
                message,
            )
            return
        if failures:
            _emit_background_signal(
                self,
                "local_model_download_finished",
                worker_token,
                False,
                f"Download failed: {' | '.join(failures)}",
            )
            return
        if not successes:
            # Nothing downloaded, nothing failed, and no Cancel with anything
            # of its own to report. Not reachable through the UI at HEAD --
            # the loop only leaves with an empty `successes` when it never
            # popped an entry, which means an empty queue, which a live
            # worker only sees after it has consumed a Cancel -- but the
            # answer it fell through to was "Downloaded: " naming no model,
            # in the success colour, which is the worst possible report for a
            # state nobody can explain.
            _emit_background_signal(
                self,
                "local_model_download_finished",
                worker_token,
                False,
                "No downloads ran.",
            )
            return
        _emit_background_signal(
            self,
            "local_model_download_finished",
            worker_token,
            True,
            f"Downloaded: {', '.join(successes)}",
        )

    @staticmethod
    def _canceled_drain_summary(
        events: list[tuple[str, str]],
        cleaned_files: int,
        cleaned_bytes: int,
        *,
        cleanups: list[tuple[str, _CleanupOutcome]],
    ) -> str:
        """The Cancel first, then the cleanup, then what happened in order.

        `resumed = canceled and bool(successes or failures)` -- the first
        shape -- read a model that finished *before* the Cancel as the drain
        having resumed after it, so the commonest Cancel there is (two models
        queued, the first done, the second killed) reported "Downloaded: A
        (an earlier download was canceled)" in the success colour, dropped
        the incomplete-file cleanup and never named the killed model. The
        second shape split the lists at one "before the cancel" snapshot,
        which two Cancels in a drain overwrite, and named only the download
        a Cancel killed -- never the queued entries it removed. A timeline
        has neither problem: consecutive events of one kind are grouped, and
        every group after the first starts with "Then".

        The cleanup sentence reports the *state* of the cleanup and not only
        its file count. "No incomplete files remained." was printed for every
        zero, and three of those zeros never looked at a disk: partials kept
        for a parked download to resume, an entry cancelled while it was
        still waiting for the download slot, and a drain in which no download
        was interrupted at all (a Cancel that only emptied the queue). The
        last of those has nothing to say about incomplete files, so it says
        nothing; the other two say why the files were left alone.

        A removal and a deliberate keep can both happen in one drain, for two
        different models, so the removal sentence is independent of the ones
        that follow it -- and those name their models (`cleanups` is one
        `(model, outcome)` per entry), because two Cancels in one drain, the
        first killing a download and the second hitting an entry still
        waiting for the slot, read "Removed 3 incomplete files" beside
        "Incomplete files were left in place" as a contradiction. "No
        incomplete files remained." is the only sentence that claims the
        disk was read, and it speaks only when nothing else does.
        """
        parts = ["Download canceled."]
        if cleaned_files:
            cleanup_mb = cleaned_bytes / 1_000_000.0
            parts.append(
                f"Removed {cleaned_files} incomplete file"
                f"{'s' if cleaned_files != 1 else ''} ({cleanup_mb:.1f} MB)."
            )
        kept = [name for name, c in cleanups if c.state == _CLEANUP_KEPT]
        skipped = [name for name, c in cleanups if c.state == _CLEANUP_SKIPPED]
        left = [(name, c.left_files) for name, c in cleanups if c.left_files]
        if kept:
            parts.append(
                f"Incomplete files of {_names_phrase(kept)} were kept: another "
                "download is waiting to resume them."
            )
        if skipped:
            whose = "their downloads" if len(skipped) > 1 else "its download"
            parts.append(
                f"Incomplete files of {_names_phrase(skipped)} were left in "
                f"place: {whose} had not started yet."
            )
        for name, count in left:
            # A file another program still holds is on the disk whatever the
            # removal count says; reported as absent, the user went looking
            # for gigabytes that were still there.
            parts.append(
                f"{count} incomplete file{'s' if count != 1 else ''} of {name} "
                "could not be removed: still in use."
            )
        if not (kept or skipped or left or cleaned_files) and any(
            c.state == _CLEANUP_RAN for _name, c in cleanups
        ):
            parts.append("No incomplete files remained.")
        groups: list[tuple[str, list[str]]] = []
        for kind, name in events:
            if groups and groups[-1][0] == kind:
                groups[-1][1].append(name)
            else:
                groups.append((kind, [name]))
        for index, (kind, names) in enumerate(groups):
            label, separator = _DRAIN_EVENT_LABELS[kind]
            if index:
                label = f"Then {label[0].lower()}{label[1:]}"
            parts.append(f"{label}: {separator.join(names)}.")
        return " ".join(parts)

    def _on_local_model_download_progress(self, worker_token: int, text: str) -> None:
        if (
            worker_token != self._local_model_download_worker_token
            or self._local_model_download_cancel_event.is_set()
        ):
            return
        self._set_local_models_action_text(text, "#555")
        self._refresh_local_models_list()
        # Only let the progress refresh speak when this tab's worker actually
        # holds the slot. While it is queued, the message just set above is the
        # accurate one and the refresh would replace it with another download's
        # percentage.
        if self._local_model_download_active is not None:
            self._refresh_local_model_download_progress()
        self._local_model_download_progress_timer.start()
        self._update_local_model_actions()

    def _refresh_local_model_download_progress(self) -> None:
        if not hasattr(self, "local_model_download_progress_bar"):
            return
        _snapshot_active, queued, running = self._local_model_download_snapshot()
        cancel = getattr(self, "_local_model_download_cancel_event", None)
        if running and cancel is not None and cancel.is_set():
            return
        if model_download_coordinator().waiting_for_other_process():
            # Blocked on a *different process* holding the cache directory.
            # `coordinator.active()` is None in that case, so without this
            # the tab printed "Starting 'X'" and then hung silently -- the
            # same "0% forever" symptom the slot was built to remove. The
            # progress bar deliberately stays hidden: nothing is being
            # written here, so any percentage would be invented.
            self.local_models_action_label.setStyleSheet("color: #0d47a1;")
            self.local_models_action_label.setText(
                "Waiting for another program to finish using the model "
                "cache. The download starts as soon as it is free."
            )
            self._show_download_widgets(False)
            self._local_model_download_bar_shown = False
            return
        # Deliberately not the snapshot's first element: that folds in a merely
        # *claimed* entry (popped, still waiting for the slot). A claimed entry
        # has no worker or percentage yet.
        downloading = self._local_model_download_active
        if not running or downloading is None:
            # A download the *controller* started (the user selected an
            # uncached model and pressed Save) is the same single download as
            # far as the user is concerned, so show its progress here too
            # instead of leaving this tab looking idle.
            preload_active = self._preload_downloading_model()
            if not preload_active:
                return
            model_name, model_dir = preload_active, self.model_dir_edit.text().strip()
            queued = []
            from_preload = True
        else:
            model_name, model_dir = downloading
            from_preload = False
        # A queued download can replace the preload shown on the previous
        # poll, including when both use the same model in different folders.
        progress_target = (model_name, None if from_preload else model_dir)
        tracker = self._local_model_download_speed_tracker
        if (
            getattr(self, "_local_model_download_progress_target", progress_target)
            != progress_target
        ):
            tracker.reset()
        self._local_model_download_progress_target = progress_target
        sample = self._download_sample(from_preload=from_preload)
        progress = tracker.measure(
            model_name,
            0 if sample is None else sample.downloaded_bytes,
            reported_total_bytes=0 if sample is None else sample.total_bytes,
            display_name=local_model_short_label(model_name),
            from_downloader=sample is not None,
            rate_bytes=None if sample is None else sample.transferred_bytes,
            reading_at=None if sample is None else sample.measured_at,
        )

        self.local_models_action_label.setStyleSheet("color: #0d47a1;")
        self.local_models_action_label.setText(
            format_model_download_progress(
                progress,
                mirror_host=self._download_mirror_host(from_preload=from_preload),
            )
        )
        if progress.percent is None:
            self.local_model_download_progress_bar.setRange(0, 0)
        else:
            self.local_model_download_progress_bar.setRange(0, 100)
            self.local_model_download_progress_bar.setValue(progress.percent)
            self.local_model_download_progress_bar.setFormat("%p%")
        self._set_download_queue_line(
            [local_model_short_label(name) for name, _model_dir in queued]
        )
        self._show_download_widgets(True)
        self._local_model_download_bar_shown = True

    def _download_sample(self, *, from_preload: bool):
        """The worker's own byte counters, or None when it has none.

        For a pinned model the caller waits for the worker's verified
        baseline before it credits any bytes on disk.

        The two sources are never mixed: which download is being shown was
        decided by the caller, and the other one's sample is about a different
        model.
        """
        if from_preload:
            return self._preload_download_sample()
        with self._local_model_download_lock:
            # getattr for the same reason the snapshot uses it: the
            # visibility tests drive this mixin with a light stub.
            process = getattr(self, "_local_model_download_process", None)
        return model_download_process_progress(process)

    def _preload_download_sample(self):
        """The controller's preload download sample, if it is reporting one."""
        getter = getattr(
            getattr(self, "_controller", None), "preload_download_progress", None
        )
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:
            return None

    def _download_mirror_host(self, *, from_preload: bool) -> str:
        """The ModelScope host serving the shown download, "" for the Hub."""
        if from_preload:
            getter = getattr(
                getattr(self, "_controller", None), "preload_download_mirror_host", None
            )
            try:
                return str(getter() or "") if callable(getter) else ""
            except Exception:
                return ""
        with self._local_model_download_lock:
            process = getattr(self, "_local_model_download_process", None)
        return model_download_process_mirror_host(process)

    def _set_download_queue_line(self, queued_labels: list[str]) -> None:
        label = getattr(self, "local_model_download_queue_label", None)
        if label is None:
            return
        text = format_download_queue_line(queued_labels)
        label.setText(text)
        label.setToolTip(text)

    def _show_download_widgets(self, visible: bool) -> None:
        """Show or hide the bar and the queue line together.

        Both retain their space while hidden, so this changes what is painted
        and never the geometry of the buttons above them.
        """
        for name in (
            "local_model_download_progress_bar",
            "local_model_download_queue_label",
        ):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setVisible(visible)

    def _set_local_models_action_text(
        self,
        text: str,
        color: str,
        *,
        allow_growth: bool = False,
    ) -> None:
        """Show a status line, without silently swallowing long messages.

        Live status uses two lines to keep the layout stable. Terminal messages
        can wrap to fit and the full string is available as a tooltip.
        """
        label = self.local_models_action_label
        if allow_growth:
            label.setMinimumHeight(self._dynamic_hint_height(label))
            label.setMaximumHeight(16777215)
        else:
            label.setFixedHeight(self._dynamic_hint_height(label))
        label.setStyleSheet(f"color: {color};")
        label.setText(text)
        label.setToolTip(text)

    def _on_local_model_download_finished(
        self,
        worker_token: int,
        success: bool,
        text: str,
    ) -> None:
        if (
            worker_token != self._local_model_download_worker_token
            or self._local_model_download_is_running()
        ):
            return
        self._active_local_model_download_thread = None
        self._local_model_download_progress_timer.stop()
        self._local_model_download_speed_tracker.reset()
        self._show_download_widgets(False)
        self._set_download_queue_line([])
        # Clear the shown-flag with it. Leaving it set let the Local tab's 1 Hz
        # watchdog run the full hide body a second later, which blanks the
        # "Downloaded X" / "Download failed: <reason>" line the user needs.
        self._local_model_download_bar_shown = False
        if success:
            color = "#1b5e20"
        elif text.startswith(
            ("Completed with errors", "Download canceled", "No downloads ran.")
        ):
            color = "#b26a00"
        else:
            color = "#b71c1c"
        self._set_local_models_action_text(text, color, allow_growth=True)
        self._refresh_local_model_views(force=True)

    def _on_cached_model_selection_changed(self) -> None:
        self._update_local_model_actions()

    def _delete_selected_cached_model(self) -> None:
        selected_items = [
            item
            for item in self.local_models_list.selectedItems()
            if bool(item.data(QtCore.Qt.UserRole + 1))
        ]
        if not selected_items:
            self.delete_selected_model_button.setEnabled(False)
            return
        names = [
            str(item.data(QtCore.Qt.UserRole) or "").strip() for item in selected_items
        ]
        names = [n for n in names if n]
        if not names:
            self.delete_selected_model_button.setEnabled(False)
            return

        # Name the folders. The inventory searches the Model Dir *and* the
        # default Hugging Face cache, so a model listed once here can live in
        # either -- and the shared default cache holds models other tools put
        # there. "This removes downloaded files from disk" did not say which.
        from .transcriber import local_faster_whisper
        from .transcriber.local_faster_whisper import cached_model_paths

        model_dir = self.model_dir_edit.text().strip()

        def find_folders() -> dict[str, tuple[Path, ...]]:
            return {
                name: tuple(
                    path.absolute() for path in cached_model_paths(name, model_dir)
                )
                for name in names
            }

        try:
            confirmed = find_folders()
        except OSError:
            _logger.exception("Failed to list the cache folders")
            self._set_local_models_action_text(
                "Could not read the model folders. Check access and try again.",
                "#b71c1c",
            )
            return
        doomed = [str(path) for paths in confirmed.values() for path in paths]
        folders = _describe_doomed_folders(doomed)
        # The default Hugging Face cache is shared: another program that uses
        # the same models (the same faster-whisper sizes, say) finds them gone.
        shared_cache = os.path.normcase(
            os.path.realpath(local_faster_whisper.default_hf_cache_dir())
        )
        if any(
            os.path.normcase(os.path.realpath(Path(path).parent)) == shared_cache
            for path in doomed
        ):
            folders += (
                "\n\nOther programs that use the Hugging Face cache share these "
                "files and would have to download them again."
            )
        labels = [local_model_short_label(name) for name in names]

        answer = QtWidgets.QMessageBox.question(
            self,
            "Delete local model",
            (
                f"Delete local cache for: {', '.join(labels)}?\n\n"
                "This removes downloaded files from disk." + folders
            ),
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return

        total_removed = 0
        errors: list[str] = []
        deleted: list[str] = []
        try:
            with model_download_coordinator().lock_caches_for_deletion(model_dir):
                if self.model_dir_edit.text().strip() != model_dir or (
                    find_folders() != confirmed
                ):
                    self._set_local_models_action_text(
                        "Model folders changed. Try again to review the current folders.",
                        "#b26a00",
                    )
                    return
                for model_name, paths in confirmed.items():
                    try:
                        total_removed += _facade().delete_cached_model(
                            model_name, model_dir, confirmed_paths=paths
                        )
                        deleted.append(model_name)
                    except Exception as exc:
                        errors.append(f"'{local_model_short_label(model_name)}': {exc}")
        except ModelCacheBusy:
            self._set_local_models_action_text(
                "A model download is running. Try again after it finishes.",
                "#b26a00",
            )
            return
        except (FileLockUnavailable, OSError):
            _logger.exception("Could not prepare model folders for deletion")
            self._set_local_models_action_text(
                "Could not access the model folders. Check access and try again.",
                "#b71c1c",
            )
            return
        # Forget the "downloaded this session" markers outside the download
        # coordinator's condition. The queue also uses this lock.
        with self._local_model_download_lock:
            self._local_model_download_completed_names.difference_update(deleted)

        if errors:
            self.local_models_action_label.setStyleSheet("color: #b71c1c;")
            self.local_models_action_label.setText(
                f"Failed to delete: {'; '.join(errors)}"
            )
        elif total_removed <= 0:
            self.local_models_action_label.setStyleSheet("color: #555;")
            self.local_models_action_label.setText(
                f"No cache directories found for: {', '.join(labels)}."
            )
        else:
            self.local_models_action_label.setStyleSheet("color: #1b5e20;")
            self.local_models_action_label.setText(
                f"Deleted {', '.join(labels)} ({total_removed} folder(s) removed)."
            )
        self._refresh_local_model_views()

    def _browse_model_dir(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select model directory", self.model_dir_edit.text()
        )
        if path:
            self.model_dir_edit.setText(path)
