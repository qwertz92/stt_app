"""Settings dialog facade.

The dialog was split from one ~6.4k-line module into cohesive mixin
siblings (settings_dialog_*.py). This module composes them into the public
SettingsDialog and keeps the dialog lifecycle/shared-UI code. Names re-
exported here stay importable/patchable as stt_app.settings_dialog.<name>.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6 import QtCore, QtGui, QtWidgets

from . import __version__
from .app_icon import load_app_icon
from .benchmark_environment import BenchmarkEnvironment
from .benchmark_history import (
    BenchmarkHistoryEntry,
    BenchmarkHistoryStore,
    BenchmarkOptions,
)

# Runs the benchmark out-of-process so heavy model loading/inference never
# freezes the Qt UI; same signature/return as the pure function, and the name
# is kept so ``stt_app.settings_dialog.run_benchmark_cases`` stays the seam
# tests patch.
from .benchmark_process import run_benchmark_cases
from .clipboard_copy import copy_text
from .config import APP_LOGGER_NAME
from .dialog_style import make_label_selectable
from .last_recording_store import LastRecordingStore
from .local_benchmark import BenchmarkCase
from .local_model_download import start_model_download_process
from .local_model_inventory_store import LocalModelInventoryStore
from .local_model_scan import scan_cached_models_out_of_process as _scan_cached_models
from .logger import AppLogger
from .model_download_progress import ModelDownloadSpeedTracker
from .provider_connection_test_store import ProviderConnectionTestStore
from .secret_store import SecretStore
from .settings_dialog_audio import _AudioTabMixin
from .settings_dialog_benchmark import (
    _BENCHMARK_RUN_BUTTON_TEXTS,
    BenchmarkResultsWindow,
    _BenchmarkMixin,
)
from .settings_dialog_general import _GeneralTabMixin
from .settings_dialog_helpers import (
    _COMPACT_LIST_ITEM_STYLESHEET,
    _COMPACT_LIST_ROW_EXTRA_PX,
    _DEFAULT_SETTINGS_DIALOG_SIZE,
    _DIALOG_SCREEN_MARGIN,
    _FIELD_HINT_MIN_WIDTH_PX,
    _GENERAL_FORM_LABEL_EXTRA_PX,
    _LOCAL_MODEL_AUTO_REFRESH_DELAY_MS,
    _LOCAL_MODEL_SCAN_SESSION_CACHE,
    _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS,
    _PROVIDER_STATUS_BADGE_HORIZONTAL_PADDING_PX,
    _PROVIDER_STATUS_BADGE_TEXTS,
    _THREAD_START_ERRORS,
    ElidingLabel,
    _app_hotkey_to_qt_hotkey_text,
    _emit_background_signal,
    _hotkey_token_set,
    _hotkeys_conflict,
    _qt_hotkey_sequence_to_app_hotkey,
    _qt_hotkey_text_to_app_hotkey,
    configure_button_row,
    exception_reason,
    hint_font,
    remote_model_values,
)
from .settings_dialog_history import _HistoryTabMixin
from .settings_dialog_hotkeys import _HotkeysTabMixin
from .settings_dialog_import import _ImportTabMixin
from .settings_dialog_local import _LocalModelsMixin
from .settings_dialog_persistence import _PersistenceMixin
from .settings_dialog_remote import _RemoteProvidersMixin
from .settings_dialog_unsaved import _UnsavedChangesMixin
from .settings_store import SettingsStore, listed_custom_models, listed_models
from .transcriber.local_faster_whisper import (
    cleanup_incomplete_model_download,
    delete_cached_model,
    estimate_cached_model_bytes,
)
from .transcript_edit_dialog import TranscriptEditDialog
from .transcript_history import (
    HistoryStorageSignature,
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
)
from .ui_feedback import BUTTON_FEEDBACK_STYLESHEET, reserve_button_width_for_texts
from .update_checker import UpdateCheckResult, check_for_updates
from .update_ui import show_update_available_dialog, show_update_status_dialog

if TYPE_CHECKING:
    from .controller import DictationController

__all__ = [
    "_DEFAULT_SETTINGS_DIALOG_SIZE",
    "_LOCAL_MODEL_SCAN_SESSION_CACHE",
    "_LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS",
    "_PROVIDER_STATUS_BADGE_TEXTS",
    "SettingsDialog",
    "TranscriptEditDialog",
    "_app_hotkey_to_qt_hotkey_text",
    "_hotkey_token_set",
    "_hotkeys_conflict",
    "_qt_hotkey_sequence_to_app_hotkey",
    "_qt_hotkey_text_to_app_hotkey",
    "_scan_cached_models",
    "cleanup_incomplete_model_download",
    "delete_cached_model",
    "estimate_cached_model_bytes",
    "run_benchmark_cases",
    "start_model_download_process",
    "threading",
    "time",
]


class SettingsDialog(
    _GeneralTabMixin,
    _HotkeysTabMixin,
    _AudioTabMixin,
    _LocalModelsMixin,
    _BenchmarkMixin,
    _RemoteProvidersMixin,
    _HistoryTabMixin,
    _ImportTabMixin,
    _PersistenceMixin,
    _UnsavedChangesMixin,
    QtWidgets.QDialog,
):
    connection_test_finished = QtCore.Signal(int, bool, str)
    import_transcription_finished = QtCore.Signal(bool, str)
    import_transcription_progress = QtCore.Signal(str)
    local_model_scan_finished = QtCore.Signal(int, str, object)
    local_model_download_progress = QtCore.Signal(int, str)
    local_model_download_finished = QtCore.Signal(int, bool, str)
    update_check_finished = QtCore.Signal(object)
    benchmark_progress = QtCore.Signal(str)
    benchmark_case_finished = QtCore.Signal(object)
    benchmark_finished = QtCore.Signal(bool, str, object)
    settings_changed = QtCore.Signal()
    # Emitted in addition to ``settings_changed`` whenever a provider API key
    # was actually written or deleted, carrying the affected provider names.
    # Keys live in the secret store, so the controller cannot tell a replaced
    # key from the settings snapshot alone, and it only has to rebuild a
    # runtime that uses the changed key.
    provider_keys_changed = QtCore.Signal(list)
    # Manual microphone-list refresh; the controller re-enumerates PortAudio
    # because it owns the streams that must be idle for that.
    audio_device_refresh_requested = QtCore.Signal()

    def __init__(
        self,
        settings_store: SettingsStore,
        secret_store: SecretStore,
        app_logger: AppLogger,
        controller: DictationController | None = None,
        last_recording_store: LastRecordingStore | None = None,
        local_model_inventory_store: LocalModelInventoryStore | None = None,
        provider_connection_test_store: ProviderConnectionTestStore | None = None,
        update_check_runner: Callable[[], UpdateCheckResult] | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings_store = settings_store
        self._secret_store = secret_store
        self._app_logger = app_logger
        self._controller = controller
        self._history_store = TranscriptHistoryStore()
        self._history_entries: list[TranscriptHistoryEntry] = []
        self._history_reload_signature: (
            tuple[HistoryStorageSignature, int, str] | None
        ) = None
        self._benchmark_history_store = BenchmarkHistoryStore()
        self._last_recording_store = last_recording_store or LastRecordingStore()
        self._local_model_inventory_store = local_model_inventory_store
        self._provider_connection_test_store = (
            provider_connection_test_store or ProviderConnectionTestStore()
        )
        self._update_check_runner = update_check_runner or check_for_updates
        self._loaded_settings = self._settings_store.load()
        # What the widgets currently show; `_populate` below reassigns it and
        # is the only place that may. Kept apart from `_loaded_settings`, which
        # tracks what was last written to disk -- the two diverge the moment a
        # save merges in a field another window changed.
        self._populated_settings = self._loaded_settings
        self._connection_test_id = 0
        self._connection_test_details: dict[int, dict[str, tuple[bool, str]]] = {}
        self._provider_key_edits: dict[str, QtWidgets.QLineEdit] = {}
        self._provider_region_combos: dict[str, QtWidgets.QComboBox] = {}
        self._provider_status_labels: dict[str, QtWidgets.QLabel] = {}
        # The Providers tab's per-row widgets, keyed by provider.
        self._provider_test_marks: dict[str, QtWidgets.QLabel] = {}
        self._provider_test_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._provider_remove_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._provider_pending_clear: set[str] = set()
        self._provider_test_history: dict[str, tuple[bool, str, str]] = {}
        self._active_local_model_scan_thread: threading.Thread | None = None
        self._local_model_scan_token = 0
        self._local_model_scan_pending = False
        self._cached_local_models: list[str] = []
        # Retired models whose folder is still on disk, from the same scan.
        self._retired_models_on_disk: list[str] = []
        self._cached_local_models_dir = ""
        self._cached_local_models_available = False
        self._local_model_auto_refresh_requested_dirs: set[str] = set()
        self._local_model_auto_refreshed_dirs: set[str] = set()
        self._local_model_inventory_loaded_from_cache_dirs: set[str] = set()
        self._local_tab_index: int | None = None
        self._benchmark_tab_index: int | None = None
        self._settings_perf_logger = logging.getLogger(APP_LOGGER_NAME)
        self._settings_perf_started_at = time.perf_counter()
        self._settings_perf_logged_first_show = False
        self._settings_perf_prewarmed_tab_indexes: set[int] = set()
        self._settings_perf_painted_tabs: set[int] = set()
        self._local_model_scan_started_at_by_token: dict[int, float] = {}
        self._active_local_model_download_thread: threading.Thread | None = None
        self._local_model_download_lock = threading.Lock()
        self._local_model_download_queue: list[tuple[str, str]] = []
        self._local_model_download_active: tuple[str, str] | None = None
        # Popped from the queue and waiting for the download slot. Kept apart
        # from _active so the progress bar only measures a model that is really
        # downloading, while the list and the duplicate check still see it.
        self._local_model_download_claimed: tuple[str, str] | None = None
        self._local_model_download_completed_names: set[str] = set()
        self._local_model_download_worker_running = False
        self._local_model_download_worker_token = 0
        self._local_model_download_cancel_event = threading.Event()
        # Queued entries the Cancel handler discarded, for the drain's
        # summary; consumed together with the cancel event, under the lock.
        self._local_model_download_removed_by_cancel: list[str] = []
        self._local_model_download_process = None
        self._local_model_download_speed_tracker = ModelDownloadSpeedTracker()
        self._local_model_download_progress_timer = QtCore.QTimer(self)
        self._local_model_download_progress_timer.setInterval(500)
        self._local_model_download_progress_timer.timeout.connect(
            self._refresh_local_model_download_progress
        )
        self._active_benchmark_thread: threading.Thread | None = None
        self._benchmark_cancel_event: threading.Event | None = None
        self._current_benchmark_cases: list[BenchmarkCase] = []
        self._current_benchmark_entry: BenchmarkHistoryEntry | None = None
        # The run the Run Benchmark window's "Show Results" button shows: the
        # last one that finished with results, None from the next start.
        self._last_finished_benchmark_entry: BenchmarkHistoryEntry | None = None
        self._current_benchmark_options: BenchmarkOptions | None = None
        self._current_benchmark_environment: BenchmarkEnvironment | None = None
        # Stored runs opened in a window of their own, keyed by
        # `BenchmarkHistoryEntry.identity_key()` so one entry never gets two
        # windows. Populated before any of them can be shown, so every path
        # that hides or closes them can read it without a guard.
        self._benchmark_result_windows: dict[
            tuple[str, str, str], BenchmarkResultsWindow
        ] = {}
        # The plan the case list shows, as `_benchmark_plan_sequence` reads
        # it; None until the list has been drawn once.
        self._benchmark_plan_sequence: tuple[tuple[str, str, str], ...] | None = None
        # The case the runner announced last (its `[Case i/N]` line): the
        # row a finished case is marked on.
        self._benchmark_plan_running_index: int | None = None
        self._remote_model_values: dict[str, str] = remote_model_values(
            self._loaded_settings
        )
        # What the last Refresh of the custom endpoint's models returned:
        # `AppSettings.custom_models`, written by Save like a widget value
        # (`_populate_setting_widgets` fills it, the unsaved-changes
        # fingerprint watches it).
        # It belongs to one base URL (`custom_models_endpoint`): every list
        # this session knows is kept per URL, and the one shown is the Base
        # URL field's (`_on_custom_endpoint_changed`).
        self._custom_fetched_models: tuple[str, ...] = listed_custom_models(
            self._loaded_settings
        )
        self._custom_models_by_endpoint: dict[str, tuple[str, ...]] = {}
        # OpenRouter's list (`AppSettings.openrouter_models`): its URL is
        # fixed, so there is one list and no per-URL bookkeeping.
        self._openrouter_fetched_models: tuple[str, ...] = listed_models(
            self._loaded_settings, "openrouter"
        )
        # The roster engines' Refresh lists (`AppSettings.discovered_models`),
        # replaced per engine only by a Refresh that returned models.
        self._discovered_models: dict[str, tuple[str, ...]] = dict(
            self._loaded_settings.discovered_models
        )
        # The engine the running (or last) Refresh was started for, and the
        # note and its error flag under the Model row, per engine of
        # `LISTED_MODEL_ENGINES`: a Refresh of one engine must not paint its
        # note under the other's picker.
        self._models_fetch_engine = "custom"
        self._models_fetch_endpoint = ""
        self._models_fetch_auth: tuple[str, str, str] | None = None
        self._model_list_auth: dict[str, tuple[str, str, str]] = {}
        self._pending_model_list_key_changes: set[str] = set()
        self._model_list_notes: dict[str, tuple[str, bool]] = {}
        self._models_fetch_id = 0
        self._active_models_fetch_thread: threading.Thread | None = None
        self._import_model_values: dict[str, str] = {
            "local": self._loaded_settings.model_size,
            **self._remote_model_values,
        }
        self._import_language_values: dict[tuple[str, str], str] = {}
        # Whether the user picked a language on the Import tab since the
        # dialog was last populated (a "visit"): "Use last recording" then
        # leaves their pick alone instead of preselecting the recording's.
        self._import_language_chosen = False
        self._active_connection_test_thread: threading.Thread | None = None
        self._active_update_check_thread: threading.Thread | None = None
        self._import_progress_message = ""
        # Monotonic seconds, not a wall-clock timestamp; see
        # `_start_import_transcription`.
        self._import_progress_started_at: float | None = None
        self._import_progress_timer = QtCore.QTimer(self)
        self._import_progress_timer.setInterval(1000)
        self._import_progress_timer.timeout.connect(self._refresh_import_progress_label)
        self._history_copy_feedback_timer = QtCore.QTimer(self)
        self._history_copy_feedback_timer.setSingleShot(True)
        self._history_copy_feedback_timer.setInterval(900)
        self._history_copy_feedback_timer.timeout.connect(
            self._reset_history_copy_feedback
        )
        self._import_copy_feedback_timer = QtCore.QTimer(self)
        self._import_copy_feedback_timer.setSingleShot(True)
        self._import_copy_feedback_timer.setInterval(900)
        self._import_copy_feedback_timer.timeout.connect(
            self._reset_import_copy_feedback
        )
        self._deferred_local_model_refresh_timer = QtCore.QTimer(self)
        self._deferred_local_model_refresh_timer.setSingleShot(True)
        self._deferred_local_model_refresh_timer.timeout.connect(
            self._run_deferred_local_model_refresh
        )
        self._deferred_local_model_refresh_pending = False
        self._deferred_local_model_refresh_force = False
        self._initial_dialog_size_applied = False
        self._shutdown_started = False

        # The installed version is otherwise visible only inside the update
        # dialog; the title costs no layout space and is what a user reads
        # off when reporting a problem.
        self.setWindowTitle(f"Dictation Settings - stt_app {__version__}")
        self.setWindowIcon(load_app_icon())
        self.setModal(False)
        self.setWindowFlag(QtCore.Qt.Window, True)
        self.setWindowFlag(QtCore.Qt.WindowSystemMenuHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMinimizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMaximizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowCloseButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowContextHelpButtonHint, False)
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, False)
        self.setMinimumSize(520, 400)
        self._default_dialog_size = QtCore.QSize(_DEFAULT_SETTINGS_DIALOG_SIZE)
        self.resize(self._default_dialog_size)

        self.connection_test_finished.connect(self._on_connection_test_finished)
        self.import_transcription_progress.connect(
            self._on_import_transcription_progress
        )
        self.import_transcription_finished.connect(self._finish_import_transcription)
        self.local_model_scan_finished.connect(self._on_local_model_scan_finished)
        self.local_model_download_progress.connect(
            self._on_local_model_download_progress
        )
        self.local_model_download_finished.connect(
            self._on_local_model_download_finished
        )
        self.update_check_finished.connect(self._on_update_check_finished)
        self.benchmark_progress.connect(self._on_benchmark_progress)
        self.benchmark_case_finished.connect(self._on_benchmark_case_finished)
        self.benchmark_finished.connect(self._on_benchmark_finished)
        phase_started_at = time.perf_counter()
        self._build_ui()
        devices_refreshed = getattr(self._controller, "audio_devices_refreshed", None)
        if devices_refreshed is not None:
            devices_refreshed.connect(self.refresh_microphone_options)
        self._let_wrapped_labels_narrow()
        self._log_settings_timing("build_ui", phase_started_at)
        self.tabs.currentChanged.connect(self._on_settings_tab_changed)
        self._install_unsaved_changes_tracking()
        phase_started_at = time.perf_counter()
        self._populate(self._loaded_settings)
        self._log_settings_timing("populate", phase_started_at)
        phase_started_at = time.perf_counter()
        # Before the initial size, not only after the first show: the size
        # follows the minimum, so the window opens as wide as it needs instead
        # of opening narrower and widening a moment later.
        self._pin_content_minimum_width()
        self._apply_initial_dialog_size()
        self._log_settings_timing("initial_size", phase_started_at)
        self._log_settings_timing("dialog_init", self._settings_perf_started_at)

    def _build_ui(self) -> None:
        self.setStyleSheet(self._dialog_scrollbar_stylesheet())
        self._disable_combo_popup_effects()
        # --- Engine indicator bar (always visible) ---
        # Elided rather than grown: it names the active selection and, while
        # one is pending, the one Save would switch to -- two model names
        # that together can outgrow the dialog's minimum width.
        self.engine_indicator = ElidingLabel()
        self.engine_indicator.setAlignment(QtCore.Qt.AlignCenter)
        self.engine_indicator.setStyleSheet(
            "font-weight: bold; padding: 4px; border-radius: 4px;"
        )

        # --- Tab widget ---
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.tabBar().setElideMode(QtCore.Qt.ElideRight)
        self.tabs.setStyleSheet(
            """
            QTabBar::tab {
                padding: 6px 18px;
                margin-right: 2px;
                border: 1px solid #bbb;
                border-bottom: 2px solid #bbb;
                border-top-left-radius: 4px;
                border-top-right-radius: 4px;
                background: #e8e8e8;
            }
            QTabBar::tab:selected {
                background: #ffffff;
                border-bottom-color: #1a73e8;
                color: #0d47a1;
            }
            QTabBar::tab:hover:!selected {
                background: #d6e4f0;
            }
            QTabBar::tab:selected:hover {
                background: #ffffff;
            }
            """
        )
        self._build_general_tab()
        self._build_hotkeys_tab()
        self._build_audio_tab()
        self._build_local_tab()
        self._build_remote_tab()
        self._build_history_tab()
        self._build_import_tab()
        self._build_benchmark_tab()

        # --- Bottom buttons ---
        self.copy_diag_button = QtWidgets.QPushButton("Copy diagnostics")
        self.copy_diag_button.clicked.connect(self._copy_diagnostics)
        self.check_updates_button = QtWidgets.QPushButton("Check for updates")
        self.check_updates_button.clicked.connect(self._check_for_updates)

        save_button = QtWidgets.QPushButton("Save")
        self._save_button = save_button
        close_button = QtWidgets.QPushButton("Close")
        self._close_button = close_button
        save_button.clicked.connect(self._save)
        # Through the unsaved-changes prompt; `reject()` itself stays silent,
        # because every programmatic dismissal goes through it.
        close_button.clicked.connect(self._request_close)

        # Elided, never clipped or grown: a failed save writes its whole
        # exception message here, which as a plain label raised the dialog's
        # own minimum hint to the text's width -- 1360 px for a 172-character
        # `WinError 5` -- for the seconds it showed.
        self._save_status_label = ElidingLabel()
        self._save_status_label.setAlignment(
            QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter
        )
        make_label_selectable(self._save_status_label)
        self._save_status_label.setStyleSheet("color: #2e7d32; font-weight: bold;")
        self._save_status_timer = QtCore.QTimer(self)
        self._save_status_timer.setSingleShot(True)
        self._save_status_timer.setInterval(3000)
        # Cleared, then "Unsaved changes" again if an edit is still pending:
        # a save's confirmation must not hide an edit made right after it.
        self._save_status_timer.timeout.connect(self._on_save_status_timeout)

        buttons = QtWidgets.QHBoxLayout()
        self._configure_button_row(buttons)
        buttons.addWidget(self.copy_diag_button)
        buttons.addWidget(self.check_updates_button)
        # The status label takes the space a stretch used to hold: right-
        # aligned, its text still ends beside Save, and a width policy the
        # layout ignores means no message can widen the row.
        buttons.addWidget(self._save_status_label, 1)
        buttons.addWidget(save_button)
        buttons.addWidget(close_button)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        root.addWidget(self.engine_indicator)
        root.addWidget(self.tabs, 1)
        root.addLayout(buttons)
        # After the root layout, not before it: this walks the dialog's
        # children, and until `self.tabs` is parented here every combo inside
        # a tab is invisible to it (see the docstring).
        self._configure_combo_popups()
        self._reserve_feedback_button_widths()

    def _set_bottom_status(self, text: str, color: str = "#2e7d32") -> None:
        self._save_status_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        # The label's own `setText` carries the whole message into its tooltip.
        self._save_status_label.setText(text)

    def _reserve_feedback_button_widths(self) -> None:
        for button, texts in (
            (getattr(self, "history_copy_button", None), ("Copy selected", "Copied")),
            (getattr(self, "import_copy_button", None), ("Copy result", "Copied")),
            (
                getattr(self, "open_benchmark_window_button", None),
                _BENCHMARK_RUN_BUTTON_TEXTS,
            ),
        ):
            if isinstance(button, QtWidgets.QPushButton):
                reserve_button_width_for_texts(button, texts)
        self._pin_benchmark_header_row_height()
        self._pin_benchmark_history_columns()

    def _pin_content_minimum_width(self) -> None:
        """Never let the dialog be narrower than its widest content.

        Three things decide the width at which nothing is clipped, elided or
        scrolls sideways, and the pin covers all three:

        - **The tab bar.** Its titles need 771 px at 9 pt; below that
          `usesScrollButtons` hides tabs behind two arrows, and the tab a
          note sends the user to ("set the key on the Providers tab") is then
          not on screen.
        - **The widest settings page.** The seven settings tabs are
          `QScrollArea`s, and a scroll area answers a fixed 58 px as its own
          minimum whatever it holds -- so the tab widget's hint, which this
          used to read alone, never saw them, and at the old 611 px minimum
          Transcription scrolled sideways by 38 px, Hotkeys & Display and
          Audio by 36 px and Models by 124 px (measured at 9 pt). The
          content's own minimum plus a vertical scrollbar is what a page
          needs.
        - **The Benchmark page**, a scroll area like the rest since
          2026-10-09. Its content reports its full width only once it has been
          painted (see docs/agents/settings-dialog.md), so this also runs
          after every show and tab switch.

        It measures the tab widget and its pages, never the dialog: the root
        layout also holds the bottom status line, whose text after a failed
        save is the whole exception message, and reading the dialog's own
        hint while such a message showed pinned 3077 px for the life of the
        app. It only ever raises the minimum, and it stops at the screen -- a
        minimum the screen cannot host puts Save and Close past its edge. That
        includes a minimum an earlier, wider screen allowed: the dialog lives
        as long as the app and can be opened on another monitor, and since
        the pin now also runs at construction, the screen it was built on is
        not necessarily the one it shows on.
        """
        needed = self._content_minimum_width()
        root_layout = self.layout()
        if root_layout is not None:
            margins = root_layout.contentsMargins()
            needed += margins.left() + margins.right()
        target = max(needed, self.minimumWidth())
        available = self._available_dialog_size().width()
        if available > 0:
            target = min(target, available)
        if target != self.minimumWidth():
            self.setMinimumWidth(target)

    def _let_wrapped_labels_narrow(self) -> None:
        """No wrapped label may set the dialog's minimum width.

        A word-wrapped `QLabel` reports its longest word as its minimum width,
        and `_pin_content_minimum_width` reads every page's minimum and only
        ever raises. So one unbroken token in a status line -- a path in the
        Import tab's "Selected:" line (1538 px for 346 characters), a URL in a
        provider's error, a folder in a download failure -- kept the dialog
        that wide for the life of the app. An explicit minimum width replaces
        the hint in every layout (`qSmartMinSize`), so one pixel lets such a
        label narrow past the token, which is then cut off at the label's edge
        rather than moving anything. Ordinary words never reach that edge: the
        pages' own controls keep them far wider than any word. A label built
        after this runs is not covered.
        """
        for index in range(self.tabs.count()):
            for label in self.tabs.widget(index).findChildren(QtWidgets.QLabel):
                if label.wordWrap() and label.minimumWidth() == 0:
                    label.setMinimumWidth(1)

    def _content_minimum_width(self) -> int:
        """The narrowest the tab widget can be with nothing cut off."""
        tabs = self.tabs
        current = tabs.currentWidget()
        stack = current.parentWidget() if current is not None else None
        stack_minimum = stack.minimumSizeHint().width() if stack is not None else 0
        # What the tab widget adds around its pages (its pane frame), asked of
        # the style that draws it. It used to be read as the tab widget's
        # minimum minus the page stack's, which holds only while a page wider
        # than the scrolling tab bar sets the stack's minimum: with every page
        # a `QScrollArea` the stack answered 72 px and the bar's 133 px set the
        # tab widget's, so the "frame" came out 61 px instead of 6 and pinned
        # the dialog 55 px too wide (9 pt).
        frame_option = QtWidgets.QStyleOptionTabWidgetFrame()
        frame_option.initFrom(tabs)
        frame = (
            tabs.style()
            .sizeFromContents(
                QtWidgets.QStyle.CT_TabWidget, frame_option, QtCore.QSize(0, 0), tabs
            )
            .width()
        )
        pages = stack_minimum
        for index in range(tabs.count()):
            page = tabs.widget(index)
            if isinstance(page, QtWidgets.QScrollArea) and page.widget() is not None:
                scrollbar = page.verticalScrollBar().sizeHint().width()
                pages = max(
                    pages,
                    page.widget().minimumSizeHint().width()
                    + scrollbar
                    + 2 * page.frameWidth(),
                )
        tab_bar = tabs.tabBar().sizeHint().width()
        return max(pages + frame, tab_bar + frame)

    def _restore_default_dialog_size(self) -> None:
        target_size = self._refresh_default_dialog_size()
        self.resize(target_size)

    def _apply_initial_dialog_size(self) -> None:
        if self._initial_dialog_size_applied:
            return
        self._initial_dialog_size_applied = True
        self._restore_default_dialog_size()

    def _refresh_default_dialog_size(self) -> QtCore.QSize:
        target_size = self._preferred_dialog_size()
        available_size = self._available_dialog_size()
        if available_size.isValid():
            target_size = target_size.boundedTo(available_size)
        self._default_dialog_size = QtCore.QSize(target_size)
        return QtCore.QSize(target_size)

    def _preferred_dialog_size(self) -> QtCore.QSize:
        preferred = QtCore.QSize(_DEFAULT_SETTINGS_DIALOG_SIZE)
        if not hasattr(self, "tabs"):
            return preferred

        self.ensurePolished()
        root_layout = self.layout()
        if root_layout is not None:
            root_layout.activate()

        current_index = self.tabs.currentIndex()
        updates_enabled = self.updatesEnabled()
        blocker = QtCore.QSignalBlocker(self.tabs)
        self.setUpdatesEnabled(False)
        try:
            for index in range(self.tabs.count()):
                self.tabs.setCurrentIndex(index)
                if root_layout is not None:
                    root_layout.activate()
                preferred = preferred.expandedTo(self.sizeHint())
        finally:
            self.tabs.setCurrentIndex(current_index)
            del blocker
            self.setUpdatesEnabled(updates_enabled)
            if root_layout is not None:
                root_layout.activate()

        return preferred.expandedTo(self.minimumSize())

    def _available_dialog_size(self) -> QtCore.QSize:
        screen = (
            self.screen()
            or QtGui.QGuiApplication.screenAt(QtGui.QCursor.pos())
            or QtGui.QGuiApplication.primaryScreen()
        )
        if screen is None:
            return QtCore.QSize()
        geometry = screen.availableGeometry()
        return QtCore.QSize(
            max(0, geometry.width() - _DIALOG_SCREEN_MARGIN),
            max(0, geometry.height() - _DIALOG_SCREEN_MARGIN),
        )

    def _provider_status_badge_width(self) -> int:
        metrics = self.fontMetrics()
        text_width = max(
            metrics.horizontalAdvance(text) for text in _PROVIDER_STATUS_BADGE_TEXTS
        )
        return text_width + _PROVIDER_STATUS_BADGE_HORIZONTAL_PADDING_PX

    def _apply_shared_form_label_width(
        self,
        forms: tuple[QtWidgets.QFormLayout, ...],
    ) -> None:
        label_widgets: list[QtWidgets.QLabel] = []
        for form in forms:
            for row in range(form.rowCount()):
                item = form.itemAt(row, QtWidgets.QFormLayout.LabelRole)
                widget = item.widget() if item is not None else None
                if isinstance(widget, QtWidgets.QLabel):
                    label_widgets.append(widget)
        measured_labels = [label for label in label_widgets if label.text().strip()]
        if not measured_labels:
            return
        width = (
            max(label.sizeHint().width() for label in measured_labels)
            + _GENERAL_FORM_LABEL_EXTRA_PX
        )
        for label in label_widgets:
            label.setMinimumWidth(width)
            label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)

    def _style_note_label(self, label: QtWidgets.QLabel, *, bold: bool = False) -> None:
        # The size is the font's, not the stylesheet's: see `hint_font`.
        label.setFont(hint_font())
        style = "color: #555; padding: 0 0 6px 0;"
        if bold:
            style += " font-weight: bold;"
        label.setStyleSheet(style)

    @staticmethod
    def _style_field_hint_label(label: QtWidgets.QLabel) -> None:
        """Style a note that belongs directly to the control above it.

        Field hints intentionally have no internal bottom padding. Their
        wrapper owns the small control-to-hint gap, while the form layout owns
        the larger gap before the next field. This makes the association
        visually unambiguous without relying on platform stylesheet defaults.
        """
        label.setProperty("fieldHint", True)
        # QLabel's default word-wrapped size hint is intentionally narrow and
        # tall. Giving form hints a realistic readable width prevents the form
        # from reserving phantom lines that appear as unrelated blank space.
        label.setMinimumWidth(_FIELD_HINT_MIN_WIDTH_PX)
        label.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
        label.setFont(hint_font())
        label.setStyleSheet("color: #555; padding: 0;")

    # The shared helper, reachable as `self._configure_button_row(...)` from
    # every mixin exactly as before; the free function is what the benchmark
    # results window uses, which is not a dialog.
    _configure_button_row = staticmethod(configure_button_row)

    @staticmethod
    def _match_field_button_height(
        field: QtWidgets.QWidget,
        *buttons: QtWidgets.QAbstractButton,
    ) -> None:
        # Mark every button in the row as an inline field button first: the
        # dialog stylesheet's base QPushButton rule has a larger vertical box
        # (min-height + padding + border) than native inputs, and that QSS
        # minimum would win against the fixed height set here once the button
        # is reparented into the styled dialog — rendering it taller than its
        # field or clipped at the bottom. The inlineFieldButton stylesheet
        # rule shrinks the QSS box so the matched height wins.
        widgets: tuple[QtWidgets.QWidget, ...] = (field, *buttons)
        for widget in widgets:
            if isinstance(widget, QtWidgets.QAbstractButton):
                widget.setProperty("inlineFieldButton", True)
                style = widget.style()
                style.unpolish(widget)
                style.polish(widget)
        height = max(1, *(widget.sizeHint().height() for widget in widgets))
        for widget in widgets:
            widget.setFixedHeight(height)

    @staticmethod
    def _field_with_hint(
        control: QtWidgets.QWidget,
        *hints: QtWidgets.QLabel,
    ) -> QtWidgets.QWidget:
        """Wrap *control* and its *hints* in a tight vertical group.

        More than one hint is for a field that needs both a note that changes
        with the selection and one that does not -- the Vocabulary row, whose
        changing note says whether the selected model uses the terms while the
        static one explains how to type them. They stack in the order given,
        with the same 2 px gap that ties the first one to the control.
        """
        wrapper = QtWidgets.QWidget()
        wrapper.setProperty("fieldWithHint", True)
        layout = QtWidgets.QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(control)
        for hint in hints:
            layout.addWidget(hint)
        return wrapper

    @staticmethod
    def _configure_compact_list_widget(
        widget: QtWidgets.QListWidget,
        *,
        expand: bool = False,
        adjust_to_contents: bool = False,
    ) -> None:
        widget.setUniformItemSizes(True)
        widget.setSpacing(0)
        widget.setStyleSheet(_COMPACT_LIST_ITEM_STYLESHEET)
        widget.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        if expand:
            widget.setSizePolicy(
                QtWidgets.QSizePolicy.Expanding,
                QtWidgets.QSizePolicy.Expanding,
            )
        if adjust_to_contents:
            widget.setSizeAdjustPolicy(QtWidgets.QAbstractScrollArea.AdjustToContents)

    @staticmethod
    def _compact_list_item_size(widget: QtWidgets.QListWidget) -> QtCore.QSize:
        height = widget.fontMetrics().height() + _COMPACT_LIST_ROW_EXTRA_PX
        return QtCore.QSize(0, max(height, 18))

    @classmethod
    def _apply_compact_list_item_size(
        cls,
        widget: QtWidgets.QListWidget,
        item: QtWidgets.QListWidgetItem,
    ) -> None:
        item.setSizeHint(cls._compact_list_item_size(widget))

    @staticmethod
    def _minimum_list_height_for_rows(
        widget: QtWidgets.QListWidget,
        row_count: int,
    ) -> int:
        effective_rows = max(1, int(row_count))
        row_height = SettingsDialog._compact_list_item_size(widget).height()
        frame = widget.frameWidth() * 2
        return frame + (row_height * effective_rows) + 2

    def _dialog_scrollbar_stylesheet(self) -> str:
        return (
            BUTTON_FEEDBACK_STYLESHEET
            + """
        QScrollBar:vertical {
            width: 12px;
            background: transparent;
            margin: 0;
        }
        QScrollBar::handle:vertical {
            min-height: 36px;
            background: #c4cdd8;
            border-radius: 6px;
        }
        QScrollBar::handle:vertical:hover {
            background: #b0bac6;
        }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
            height: 0;
        }
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
            background: transparent;
        }
        QScrollBar:horizontal {
            height: 12px;
            background: transparent;
            margin: 0;
        }
        QScrollBar::handle:horizontal {
            min-width: 36px;
            background: #c4cdd8;
            border-radius: 6px;
        }
        QScrollBar::handle:horizontal:hover {
            background: #b0bac6;
        }
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
            width: 0;
        }
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
            background: transparent;
        }
        """
        )

    def _configure_combo_popups(self) -> None:
        """Scroll every combo popup by pixel, so none can paint an empty strip.

        **Call this after the root layout has parented `self.tabs`.** It walks
        the dialog's children, and called from the middle of `_build_ui` it
        reached 3 of the 21 combos -- only the pop-out Run Benchmark window's
        three, which are parented to the dialog directly -- so every combo
        inside a tab kept Qt's defaults. That is what let the reported strip
        under the last model exist at all.

        Why the scroll mode is the fix, and not the item heights.
        `QComboBox::showPopup` sizes the popup by summing
        `view->visualRect(index).height()` over the first `maxVisibleItems`
        *entries*, and `QComboBoxDelegate::sizeHint` answers
        `PM_DefaultFrameWidth` -- 2 px here -- for a separator against 30 px
        for a model row. QListView's default `ScrollPerItem` then scrolls
        whole entries: the bottom-most position shows the last N entries and
        paints the viewport's remaining height as empty space under them.
        Measured on the Model combo (15 entries with the separator, 30 px
        rows, maxVisibleItems 10 at the time): 2 px of empty viewport with 1
        to 4 models downloaded, and **28 px -- a whole row -- with 10 to 13**,
        where the separator sits outside the first ten entries so the popup is
        a full 300 px while its last ten entries measure only 272 px.
        Per-pixel scrolling ends the bottom position at the content's last
        pixel whatever the entries measure, which is also what every list and
        table in this dialog already uses.

        Deliberately *not* done here, although the version that never ran did:
        `setUniformItemSizes(True)` would give the separator a model row's
        30 px and draw a thin line in the middle of it, trading the strip for
        a gap; and replacing the view with a plain `QListView` drops Qt's own
        `QComboBoxListView`, which paints the popup background and selects
        across the whole row -- the reason the three benchmark-window combos
        look different from the rest today.

        `combo.view()` builds the popup container, so this costs 2.6 ms for
        the 21 combos at build time (measured); doing it lazily would need a
        `showPopup` override per combo class for a third of a frame.
        """
        for combo in self.findChildren(QtWidgets.QComboBox):
            # 12 rather than Qt's 10: the local Model list has 14 entries plus
            # its separator, and the dialog's own combos have asked for 12
            # since this method was written.
            combo.setMaxVisibleItems(12)
            combo.view().setVerticalScrollMode(
                QtWidgets.QAbstractItemView.ScrollPerPixel
            )

    @staticmethod
    def _disable_combo_popup_effects() -> None:
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        ui_effect_enum = getattr(QtCore.Qt, "UIEffect", None)
        for name in ("UI_AnimateCombo", "UI_AnimateMenu", "UI_FadeMenu"):
            effect = getattr(QtCore.Qt, name, None)
            if effect is None and ui_effect_enum is not None:
                effect = getattr(ui_effect_enum, name, None)
            if effect is None:
                continue
            try:
                QtWidgets.QApplication.setEffectEnabled(effect, False)
            except Exception:
                pass

    def _log_settings_timing(
        self,
        event: str,
        started_at: float,
        **fields: object,
    ) -> None:
        elapsed_ms = (time.perf_counter() - started_at) * 1000.0
        parts = [f"event={event}", f"elapsed_ms={elapsed_ms:.1f}"]
        for key, value in fields.items():
            parts.append(f"{key}={self._settings_timing_value(value)}")
        self._settings_perf_logger.info("settings_timing %s", " ".join(parts))

    @staticmethod
    def _settings_timing_value(value: object) -> str:
        if isinstance(value, float):
            return f"{value:.1f}"
        return str(value).strip().replace(" ", "_") or "-"

    def _schedule_settings_tab_prewarm(self) -> None:
        if self._local_tab_index not in self._settings_perf_prewarmed_tab_indexes:
            self._schedule_owned_callback(
                25,
                lambda: self._prewarm_settings_tabs((self._local_tab_index,)),
            )
        if self._benchmark_tab_index not in self._settings_perf_prewarmed_tab_indexes:
            self._schedule_owned_callback(
                800,
                lambda: self._prewarm_settings_tabs((self._benchmark_tab_index,)),
            )

    def _schedule_owned_callback(
        self,
        delay_ms: int,
        callback: Callable[[], None],
    ) -> None:
        """Run a delayed callback only while this dialog still exists."""
        timer = QtCore.QTimer(self)
        timer.setSingleShot(True)

        def invoke() -> None:
            try:
                callback()
            finally:
                timer.deleteLater()

        timer.timeout.connect(invoke)
        timer.start(max(0, int(delay_ms)))

    def prepare_for_first_show(self) -> None:
        self._prewarm_settings_tabs(
            (self._local_tab_index,),
            require_visible=False,
        )
        self._schedule_owned_callback(
            800,
            lambda: self._prewarm_settings_tabs(
                (self._benchmark_tab_index,),
                require_visible=False,
            ),
        )

    def reload_from_store(self) -> None:
        started_at = time.perf_counter()
        if self._background_work_active():
            self._log_settings_timing(
                "reload_from_store_deferred_busy",
                started_at,
            )
            return
        self._loaded_settings = self._settings_store.load()
        self._discard_unsaved_provider_key_edits()
        self._populate(self._loaded_settings)
        self._log_settings_timing("reload_from_store", started_at)

    def _background_work_active(self) -> bool:
        return bool(
            self._active_local_model_scan_thread is not None
            or self._local_model_download_is_running()
            or self._active_benchmark_thread is not None
            or self._active_connection_test_thread is not None
            or self._active_models_fetch_thread is not None
            or self._active_update_check_thread is not None
            or self._import_progress_started_at is not None
        )

    def _discard_unsaved_provider_key_edits(self) -> None:
        self._provider_pending_clear.clear()
        for field in self._provider_key_edits.values():
            blocker = QtCore.QSignalBlocker(field)
            field.clear()
            del blocker
        # Cleared with their signals blocked, so the Import tab's credential
        # note ("a new key is typed but not saved") would keep describing them.
        self._update_import_engine_note()

    def shutdown(self) -> None:
        """Stop dialog-owned child-process work before the application exits."""
        if self._shutdown_started:
            return
        self._shutdown_started = True

        for timer in self.findChildren(QtCore.QTimer):
            timer.stop()

        if self._local_model_download_is_running():
            self._cancel_local_model_downloads()
        if self._benchmark_cancel_event is not None:
            self._benchmark_cancel_event.set()

        self._hide_benchmark_window()
        self._close_import_file_dialog()

        # The cancellation paths above terminate the model-download process
        # directly and make the benchmark runner terminate its process tree on
        # its next short poll. Give those daemon threads a bounded opportunity
        # to finish their cleanup before Python tears the process down.
        current_thread = threading.current_thread()
        for thread in (
            self._active_local_model_download_thread,
            self._active_benchmark_thread,
        ):
            if thread is None or thread is current_thread:
                continue
            join = getattr(thread, "join", None)
            if callable(join):
                join(timeout=2.5)

        # A benchmark the join above ended handed its cases and its outcome
        # to queued signals. This runs from `aboutToQuit`, after `exec()`
        # has returned, so no loop would ever deliver them: the partial run
        # was never saved and the dialog still believed the run was active
        # (measured: 0 history entries). Deliver what is posted to this
        # dialog now, on the thread that owns it.
        if threading.current_thread() is threading.main_thread():
            QtCore.QCoreApplication.sendPostedEvents(self)

    def _prewarm_settings_tabs(
        self,
        indexes: tuple[int | None, ...],
        *,
        require_visible: bool = True,
    ) -> None:
        if require_visible and not self.isVisible():
            return
        started_at = time.perf_counter()
        warmed_tabs: list[str] = []
        for index in indexes:
            if index is None or index in self._settings_perf_prewarmed_tab_indexes:
                continue
            tab_started_at = time.perf_counter()
            self._prewarm_tab_widget(index)
            self._settings_perf_prewarmed_tab_indexes.add(index)
            tab_name = self.tabs.tabText(index)
            warmed_tabs.append(self.tabs.tabText(index))
            self._log_settings_timing(
                "tab_prewarm",
                tab_started_at,
                tab=tab_name,
            )
        if not warmed_tabs:
            return
        self._log_settings_timing(
            "tabs_prewarm",
            started_at,
            tabs=",".join(warmed_tabs),
        )

    def _prewarm_tab_widget(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is None:
            return
        self._activate_widget_layout(widget)
        if isinstance(widget, QtWidgets.QScrollArea):
            inner = widget.widget()
            if inner is not None:
                self._activate_widget_layout(inner)
        for list_widget in widget.findChildren(QtWidgets.QListWidget):
            list_widget.doItemsLayout()
            list_widget.updateGeometry()

    @staticmethod
    def _activate_widget_layout(widget: QtWidgets.QWidget) -> None:
        widget.ensurePolished()
        layout = widget.layout()
        if layout is not None:
            layout.activate()

    def _create_scroll_tab(self) -> tuple[QtWidgets.QScrollArea, QtWidgets.QWidget]:
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setSizeAdjustPolicy(QtWidgets.QAbstractScrollArea.AdjustIgnored)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        content = QtWidgets.QWidget()
        content.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )
        scroll.setWidget(content)
        return scroll, content

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        started_at = time.perf_counter()
        super().showEvent(event)
        self._apply_initial_dialog_size()
        self._schedule_owned_callback(0, self._pin_content_minimum_width)
        self._log_settings_timing("show_event", started_at)
        if not self._settings_perf_logged_first_show:
            self._settings_perf_logged_first_show = True
            self._schedule_owned_callback(
                0,
                lambda started_at=started_at: self._log_settings_timing(
                    "first_show_paint",
                    started_at,
                ),
            )
        self._schedule_settings_tab_prewarm()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if (
            event.type() == QtCore.QEvent.ActivationChange
            and self.isActiveWindow()
            and self.tabs.currentIndex() == getattr(self, "_history_tab_index", None)
        ):
            self._refresh_history_list(force=True)

    def _hide_benchmark_window(self) -> None:
        window = getattr(self, "benchmark_window", None)
        if window is not None:
            window.hide()
        # The pop-out results windows are `Qt.Window` children of this dialog
        # too, so they stay on screen unless every dismissal path hides them.
        # Hiding emits no `finished`, so they keep their place in the registry
        # and reopening the same entry raises the window it already has.
        for results_window in list(self._benchmark_result_windows.values()):
            results_window.hide()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        # QDialog.reject()/done() hide the dialog without sending closeEvent.
        # The benchmark window has Qt.Window and therefore must be hidden
        # explicitly for every dismissal path, including the Close button.
        # A minimise is not a dismissal, and Qt sends a hideEvent for it as
        # well (`QWidget::event` on the WindowStateChange): the dialog is
        # then still visible and already minimised, which no dismissal is --
        # `hide()` on a minimised dialog reads `isVisible()` False here. The
        # `Qt.Window` children follow the OS minimise on their own and come
        # back with the restore; hidden here, nothing brought them back.
        if not (self.isMinimized() and self.isVisible()):
            self._hide_benchmark_window()
            self._close_import_file_dialog()
        super().hideEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        # Spontaneous is the title bar's X (a WM_CLOSE from Windows). An
        # application quit sends a close event that is not, and must not be
        # held up: Qt 6 cancels the quit when a window refuses it.
        if event.spontaneous() and not self._confirm_close_with_unsaved_changes():
            event.ignore()
            return
        self._hide_benchmark_window()
        self._close_import_file_dialog()
        super().closeEvent(event)

    def _on_settings_tab_changed(self, _index: int) -> None:
        started_at = time.perf_counter()
        tab_name = self.tabs.tabText(_index) if 0 <= _index < self.tabs.count() else "-"
        first_visit = _index not in self._settings_perf_painted_tabs
        self._schedule_owned_callback(0, self._pin_content_minimum_width)
        self._log_settings_timing(
            "tab_change",
            started_at,
            tab=tab_name,
            first_visit=first_visit,
        )
        self._schedule_owned_callback(
            0,
            lambda index=_index, started_at=started_at: self._log_tab_paint_timing(
                index,
                started_at,
            ),
        )
        self._schedule_local_model_auto_refresh(
            delay_ms=_LOCAL_MODEL_AUTO_REFRESH_DELAY_MS
        )
        if _index == getattr(self, "_history_tab_index", None):
            self._refresh_history_list(force=True)

    def _log_tab_paint_timing(self, index: int, started_at: float) -> None:
        if not hasattr(self, "tabs") or index != self.tabs.currentIndex():
            return
        tab_name = self.tabs.tabText(index) if 0 <= index < self.tabs.count() else "-"
        first_visit = index not in self._settings_perf_painted_tabs
        self._settings_perf_painted_tabs.add(index)
        self._log_settings_timing(
            "tab_paint",
            started_at,
            tab=tab_name,
            first_visit=first_visit,
        )

    def _copy_diagnostics(self) -> None:
        text = self._app_logger.diagnostics_text()
        # Without feedback the button looks like it did nothing.
        if copy_text(text):
            line_count = len(text.splitlines())
            self._set_bottom_status(f"Diagnostics copied ({line_count} lines)")
        else:
            self._set_bottom_status(
                "Diagnostics not copied: the clipboard is in use", "#b71c1c"
            )
        self._save_status_timer.start()

    def _check_for_updates(self) -> None:
        if self._active_update_check_thread is not None:
            return
        self.check_updates_button.setEnabled(False)
        self._set_bottom_status("Checking for updates...", "#0d47a1")

        def _run() -> None:
            try:
                result = self._update_check_runner()
            except Exception as exc:
                result = UpdateCheckResult(
                    current_version="",
                    error=f"Update check failed: {exc}",
                )
            _emit_background_signal(self, "update_check_finished", result)

        thread = threading.Thread(
            target=_run,
            name="stt_app_settings_update_check",
            daemon=True,
        )
        self._active_update_check_thread = thread
        # `Thread.start()` can raise `RuntimeError` when the interpreter
        # cannot create another thread. The busy marker is already set at
        # that point, and nothing clears it but the completion signal that
        # will never arrive -- so the dialog stays busy for the rest of the
        # session: the control stays disabled and `reload_from_store` is
        # deferred forever, silently.
        try:
            thread.start()
        except _THREAD_START_ERRORS as exc:
            self._active_update_check_thread = None
            self.check_updates_button.setEnabled(True)
            self._set_bottom_status(
                f"Could not start the update check: {exception_reason(exc)}", "#b71c1c"
            )

    @QtCore.Slot(object)
    def _on_update_check_finished(self, result: object) -> None:
        self._active_update_check_thread = None
        self.check_updates_button.setEnabled(True)
        if self._shutdown_started:
            # Delivered by `shutdown()`'s own `sendPostedEvents`: the app is
            # quitting, and the modal box below held `aboutToQuit` until
            # the user closed a dialog about updates.
            return
        if not isinstance(result, UpdateCheckResult):
            result = UpdateCheckResult(
                current_version="",
                error="Update check returned an unexpected result.",
            )

        if result.update_available:
            self._set_bottom_status(f"Update {result.latest_tag} available", "#0d47a1")
            show_update_available_dialog(result, parent=self)
            return

        if result.error:
            self._set_bottom_status("Update check failed", "#b71c1c")
            show_update_status_dialog(
                parent=self,
                title="Update check failed",
                text=result.error,
                icon=QtWidgets.QMessageBox.Warning,
            )
            return
        self._set_bottom_status("Already up to date")
        self._save_status_timer.start()
