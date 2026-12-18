from __future__ import annotations

import atexit
import faulthandler
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from . import __version__, dependency_check
from .app_icon import load_app_icon
from .app_paths import appdata_root, existing_appdata_root, resolve_recordings_dir
from .clipboard_copy import copy_text, set_text_writer
from .clipboard_owner import ClipboardOwner
from .config import (
    APP_DISPLAY_NAME,
    APP_LOGGER_NAME,
    APP_USER_MODEL_ID,
    DEFAULT_CANCEL_HOTKEY_ID,
    DEFAULT_ENGINE,
    DEFAULT_REPASTE_HOTKEY_ID,
    DEFAULT_SHOW_OVERLAY_HOTKEY_ID,
    LEGACY_APP_NAME,
    QUIT_WATCHDOG_TIMEOUT_S,
    SESSION_START_LOG_MARKER,
    TRAY_CANCEL_ACTION_LABEL,
    TRAY_REPASTE_ACTION_LABEL,
)
from .controller import DictationController
from .dialog_style import (
    apply_dialog_style,
    install_selectable_message_text,
    styled_message_box,
)
from .gui_thread import GuiThreadReporter
from .history_dialog import HistoryDialog
from .hotkey import HotkeyManager, QtHotkeyEventFilter, QtPowerResumeEventFilter
from .last_recording_store import RECOVERABLE_RECORDING_STATUSES, LastRecordingStore
from .local_model_inventory_store import LocalModelInventoryStore
from .local_model_scan import scan_cached_models_out_of_process
from .logger import AppLogger, CrashLog, start_crash_reporting
from .model_download_coordinator import request_download_shutdown
from .overlay_ui import OverlayUI
from .paste_target_check import PasteTargetCheck
from .quit_dialog import QuitCoordinator
from .secret_store import KeyringSecretStore
from .settings_dialog import SettingsDialog
from .settings_dialog_helpers import model_move_notice_title, model_move_notices
from .settings_store import SettingsStore, is_mode_move
from .ssl_utils import inject_system_trust_store, sync_ca_bundle_env_vars
from .text_inserter import TextInserter, Win32ClipboardBackend
from .transcriber.base import transcript_has_gap
from .transcriber.local_webgpu_asr import (
    NODE_PACKAGES_NOTICE_TITLE,
    set_node_packages_notice_handler,
)
from .transcript_history import (
    RecoveryAudioLinkedError,
    RecoveryAudioLinks,
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
    imported_recording_id,
)
from .unfinished_recordings import (
    UnfinishedRecording,
    UnfinishedRecordingStore,
    recording_audio_matches,
    recording_files_match,
)
from .unfinished_recordings_dialog import UnfinishedRecordingsDialog
from .update_checker import (
    SKIP_STARTUP_UPDATE_CHECK_ENV_VAR,
    UpdateCheckResult,
    check_for_updates,
)
from .update_ui import show_update_available_dialog, show_update_status_dialog
from .win_tray_icon import create_tray_icon


def _set_windows_app_user_model_id() -> None:
    """Give the app its own Windows taskbar identity.

    Must run before the first window is created. Without an explicit
    AppUserModelID, Windows associates our windows with the host process
    (python.exe / pythonw.exe) and shows its generic icon on the taskbar
    button (most visibly for the Settings dialog). Setting an explicit ID
    makes Windows use the app/window icon for the taskbar button instead.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _arm_quit_watchdog(crash_log: CrashLog | None, logger) -> None:
    """End a quit that never finishes, and leave the reason in the crash log.

    A quit once removed the tray icon and then kept the process alive until
    Ctrl+C (2026-10-03), and nothing in the log said where it hung. Neither
    Ctrl+C nor Python code can rescue that: a thread blocked in native code
    never sees the signal, and once interpreter finalization starts no other
    Python thread runs. faulthandler's timer is a native thread, so it still
    writes every Python stack and exits the process.

    The stacks go to the crash log, which is open for the whole session. They
    used to go to a second handle opened on `dictation.log`, and Windows does
    not rename a file another handle holds open: a log rotation during the
    quit failed, and the logging handler then dropped every later line. The
    next start copies the dump into the log (`start_crash_reporting`).

    It also marks in the crash log that the quit began. A Windows shutdown
    runs this from inside WM_ENDSESSION and may end the process before
    `app.exec()` returns, so the session never writes its end line; with the
    mark, the next start reports a session ended during its quit instead of
    a crash.
    """
    logger.info("app_quit_started watchdog_s=%s", QUIT_WATCHDOG_TIMEOUT_S)
    if crash_log is None:
        logger.warning("app_quit_watchdog_unavailable reason=no_crash_log")
        return
    crash_log.mark_quit_started()
    faulthandler.dump_traceback_later(
        QUIT_WATCHDOG_TIMEOUT_S, repeat=False, file=crash_log.stream, exit=True
    )


def _connect_overlay_actions(overlay, controller, open_history_dialog) -> None:
    """Wire the overlay's user actions to the controller.

    Kept as its own function so the wiring can be tested by emitting the
    signals: the Error state's Insert was once connected to
    `repaste_last_transcript`, which pastes the *last transcript*, while the
    insert that failed after a streaming finalize was only the tail past the
    text already in the document -- so Insert pasted the whole dictation on
    top of it. `insert_failed_text` pastes exactly what the Error state offers.
    The tray action and the re-paste hotkey keep `repaste_last_transcript`,
    because there "the last transcript" is what the user asked for.
    """
    overlay.record_toggle_requested.connect(controller.toggle_recording)
    overlay.history_requested.connect(open_history_dialog)
    overlay.edit_requested.connect(lambda: controller.edit_last_transcript(overlay))
    overlay.retry_requested.connect(controller.retry_last_transcription)
    overlay.insert_again_requested.connect(controller.insert_failed_text)
    overlay.cancel_requested.connect(controller.cancel_current_action)
    overlay.queue_cancel_requested.connect(controller.cancel_queued_transcription)
    overlay.queue_clear_requested.connect(controller.clear_transcription_queue)
    overlay.detail_cleared.connect(controller.on_overlay_detail_cleared)
    overlay.opacity_changed.connect(controller.set_overlay_opacity_percent)
    overlay.always_on_top_changed.connect(controller.set_overlay_always_on_top)
    overlay.language_changed.connect(controller.set_language_mode)
    overlay.microphone_changed.connect(controller.set_input_device_name)
    overlay.microphone_menu_requested.connect(
        controller.refresh_overlay_microphone_options
    )


class _UnsavedTranscriptDialog(QtWidgets.QDialog):
    """Offer a manual copy without taking focus away from the new recording."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.setWindowTitle("Unsaved transcript")
        apply_dialog_style(self)
        self.text_view = QtWidgets.QPlainTextEdit()
        self.text_view.setPlainText(text)
        self.text_view.setReadOnly(True)
        self.text_view.setAccessibleName("Transcript")
        self.status = QtWidgets.QLabel(
            "History could not save this transcript. Copy it before closing."
        )
        self.status.setWordWrap(True)
        self.copy_button = QtWidgets.QPushButton("Copy transcript")
        self.copy_button.setProperty("primary", True)
        self.copy_button.clicked.connect(self._copy)
        close_button = QtWidgets.QPushButton("Close")
        close_button.clicked.connect(self.close)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.copy_button)
        buttons.addWidget(close_button)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.text_view)
        layout.addLayout(buttons)
        self.resize(490, 260)
        self._text = text

    def _copy(self) -> None:
        self.status.setText(
            "Copied. Paste the transcript somewhere safe before closing."
            if copy_text(self._text)
            else "Copy failed. Select the text and copy it manually or try again."
        )


def _connect_tray_notifications(tray_icon, controller) -> None:
    """Wire the controller's out-of-band reports to tray notifications.

    Each is a message the overlay cannot carry: a queued transcription's
    failure and a queued transcript that was produced but not pasted, both
    while a live session may own the overlay, and an error raised while a
    recording or a transcription is in flight -- painted over "Listening"
    until wave 12, when the opacity slider's save refused by a locked
    `settings.json` told the user the recording had failed while the
    microphone kept recording underneath. Its own function so the wiring is
    pinned by emitting the signals at a fake tray.
    """

    def _notify_background_failure(message: str) -> None:
        # The overlay belongs to the live session, so a queued job's failure is
        # reported here as well; without it the failure was invisible.
        tray_icon.showMessage(
            "Transcription failed",
            message,
            QtWidgets.QSystemTrayIcon.Warning,
            10000,
        )

    def _notify_background_insertion_failure(message: str) -> None:
        # A queued transcript that was produced but not pasted is just as lost
        # to the user as a failed transcription; both must be reported.
        tray_icon.showMessage(
            "Transcript not inserted",
            message,
            QtWidgets.QSystemTrayIcon.Warning,
            10000,
        )

    def _notify_busy_overlay_error(message: str) -> None:
        tray_icon.showMessage(
            APP_DISPLAY_NAME,
            message,
            QtWidgets.QSystemTrayIcon.Warning,
            10000,
        )

    tray_icon._unsaved_dialogs = {}

    def _show_unsaved_result(token: int, text: str) -> None:
        def dismissed() -> None:
            tray_icon._unsaved_dialogs.pop(token, None)
            controller.dismiss_unsaved_background_result(token)

        dialog = _UnsavedTranscriptDialog(text)
        tray_icon._unsaved_dialogs[token] = dialog
        dialog.finished.connect(dismissed)
        dialog.show()
        tray_icon.showMessage(
            "Transcript not saved",
            "Use Copy transcript in the Unsaved transcript window.",
            QtWidgets.QSystemTrayIcon.Warning,
            10000,
        )

    controller.unsaved_background_result.connect(_show_unsaved_result)
    controller.background_transcription_failed.connect(_notify_background_failure)
    controller.background_insertion_failed.connect(_notify_background_insertion_failure)

    def _notify_clipboard_restore_failure(message: str) -> None:
        # The paste itself was reported long before; this is the user's own
        # clipboard content, which they will reach for next.
        tray_icon.showMessage(
            "Clipboard not restored",
            message,
            QtWidgets.QSystemTrayIcon.Warning,
            10000,
        )

    controller.busy_overlay_error.connect(_notify_busy_overlay_error)
    controller.clipboard_restore_failed.connect(_notify_clipboard_restore_failure)

    def _notify_node_packages_not_updated(message: str) -> None:
        # The models still work; this is the one place the user learns that
        # the update after a `git pull` did not happen and why.
        tray_icon.showMessage(
            NODE_PACKAGES_NOTICE_TITLE,
            message,
            QtWidgets.QSystemTrayIcon.Warning,
            10000,
        )

    controller.node_packages_not_updated.connect(_notify_node_packages_not_updated)
    # Called from the worker thread that starts the Node runner; the signal
    # carries it to the Qt thread.
    set_node_packages_notice_handler(controller.node_packages_not_updated.emit)


def _report_profile_failure(location: str) -> None:
    styled_message_box(
        icon=QtWidgets.QMessageBox.Critical,
        title=APP_DISPLAY_NAME,
        text=(
            f"{APP_DISPLAY_NAME} could not open its settings folder, lock, or log. "
            f"Check that you can write to this location and try again.\n\n{location}"
        ),
        buttons=QtWidgets.QMessageBox.Ok,
        default_button=QtWidgets.QMessageBox.Ok,
    ).exec()


def _try_profile_lock(profile: Path) -> tuple[QtCore.QLockFile, bool]:
    instance_lock = QtCore.QLockFile(str(profile / "stt_app.lock"))
    instance_lock.setStaleLockTime(0)
    return instance_lock, instance_lock.tryLock(0)


def run() -> int:
    # SSL: trust OS certificate store (handles corporate proxies like Zscaler)
    # and synchronize env vars so all HTTP libraries use the same CA bundle.
    inject_system_trust_store()
    sync_ca_bundle_env_vars()

    _set_windows_app_user_model_id()

    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(APP_DISPLAY_NAME)
    app.setWindowIcon(load_app_icon())
    app.setQuitOnLastWindowClosed(False)
    # Qt message boxes are not selectable by default, so an error could only be
    # retyped or screenshotted. One filter covers every box the app raises,
    # including the ones built by the QMessageBox convenience statics.
    install_selectable_message_text(app)

    try:
        profile = appdata_root()
        instance_lock, acquired = _try_profile_lock(profile)
        if profile.name == LEGACY_APP_NAME:
            # A launch may have migrated the directory between discovering
            # it and taking this lock. The current profile must share one lock.
            current_profile = existing_appdata_root()
            if current_profile is not None and current_profile != profile:
                if acquired:
                    instance_lock.unlock()
                profile = current_profile
                instance_lock, acquired = _try_profile_lock(profile)
    except OSError as exc:
        _report_profile_failure(exc.filename or str(exc))
        return 1
    if not acquired:
        if instance_lock.error() != QtCore.QLockFile.LockError.LockFailedError:
            _report_profile_failure(str(profile))
            return 1
        styled_message_box(
            icon=QtWidgets.QMessageBox.Information,
            title=APP_DISPLAY_NAME,
            text=f"{APP_DISPLAY_NAME} is already running.",
            buttons=QtWidgets.QMessageBox.Ok,
            default_button=QtWidgets.QMessageBox.Ok,
        ).exec()
        return 0

    try:
        app_logger = AppLogger()
    except OSError as exc:
        _report_profile_failure(exc.filename or str(profile))
        return 1
    logger = app_logger.get_logger(APP_LOGGER_NAME)
    # Marks where a session begins. "Copy diagnostics" cuts here so the copied
    # text covers exactly the current run instead of an arbitrary line count.
    logger.info("%s version=%s", SESSION_START_LOG_MARKER, __version__)
    # Before anything that can crash: native crashes and uncaught exceptions
    # must leave a trace, and the log says how the previous session ended.
    crash_log = start_crash_reporting(
        app_logger.log_path.parent, logger, version=__version__
    )

    settings_store = SettingsStore()
    secret_store = KeyringSecretStore()
    history_store = TranscriptHistoryStore()
    last_recording_store = LastRecordingStore()
    unfinished_recording_store = UnfinishedRecordingStore()
    local_model_inventory_store = LocalModelInventoryStore()
    startup_settings = settings_store.load()
    _schedule_startup_local_model_inventory_refresh(
        local_model_inventory_store,
        startup_settings.model_dir,
    )

    overlay = OverlayUI()
    overlay.set_opacity_percent(startup_settings.overlay_opacity_percent)
    overlay.set_always_on_top(startup_settings.overlay_always_on_top)
    overlay.move_to_corner(startup_settings.overlay_corner)
    overlay.show()

    hotkey_manager = HotkeyManager()
    cancel_hotkey_manager = HotkeyManager(hotkey_id=DEFAULT_CANCEL_HOTKEY_ID)
    show_overlay_hotkey_manager = HotkeyManager(
        hotkey_id=DEFAULT_SHOW_OVERLAY_HOTKEY_ID
    )
    repaste_hotkey_manager = HotkeyManager(hotkey_id=DEFAULT_REPASTE_HOTKEY_ID)
    # The transcript is announced on the clipboard and handed out by a window
    # of this process, so a paste learns whether its target fetched the text.
    text_inserter = TextInserter(backend=Win32ClipboardBackend(owner=ClipboardOwner()))
    # Every Copy action of the app writes through the same backend
    # (`clipboard_copy`), never through Qt.
    set_text_writer(text_inserter.copy_text)
    # An announced transcript exists only while this process answers for
    # it. `aboutToQuit` closes the inserter (below); this covers an exit
    # that never gets there, such as an exception out of `run`. A kill
    # runs neither (docs/agents/known-limitations.md).
    atexit.register(text_inserter.close)

    controller = DictationController(
        settings_store=settings_store,
        hotkey_manager=hotkey_manager,
        cancel_hotkey_manager=cancel_hotkey_manager,
        overlay=overlay,
        text_inserter=text_inserter,
        logger=logger,
        secret_store=secret_store,
        history_store=history_store,
        last_recording_store=last_recording_store,
        show_overlay_hotkey_manager=show_overlay_hotkey_manager,
        repaste_hotkey_manager=repaste_hotkey_manager,
        paste_target_check=PasteTargetCheck(),
        unfinished_recording_store=unfinished_recording_store,
    )

    event_filter = QtHotkeyEventFilter(
        hotkey_manager,
        controller.toggle_recording_from_hotkey,
        with_message_time=True,
    )
    cancel_event_filter = QtHotkeyEventFilter(
        cancel_hotkey_manager,
        controller.cancel_current_action,
    )
    show_overlay_event_filter = QtHotkeyEventFilter(
        show_overlay_hotkey_manager,
        controller.bring_overlay_to_front,
    )
    repaste_event_filter = QtHotkeyEventFilter(
        repaste_hotkey_manager,
        controller.repaste_last_transcript,
    )
    app.installNativeEventFilter(event_filter)
    app.installNativeEventFilter(cancel_event_filter)
    app.installNativeEventFilter(show_overlay_event_filter)
    app.installNativeEventFilter(repaste_event_filter)
    power_resume_timer = QtCore.QTimer(app)
    power_resume_timer.setSingleShot(True)
    power_resume_timer.setInterval(750)
    power_resume_timer.timeout.connect(
        lambda: _restore_after_system_resume(controller, overlay)
    )
    power_resume_filter = QtPowerResumeEventFilter(power_resume_timer.start)
    app.installNativeEventFilter(power_resume_filter)

    history_dialog_presenter = _HistoryDialogPresenter(
        history_store=history_store,
        settings_store=settings_store,
        on_history_limit_changed=controller.set_history_max_items,
        last_recording_store=last_recording_store,
        controller=controller,
    )
    open_history_dialog = history_dialog_presenter.open

    _connect_overlay_actions(overlay, controller, open_history_dialog)

    try:
        controller.initialize()
    except Exception as exc:
        overlay.set_state("Error", str(exc))
        logger.exception("Failed to initialize controller")

    tray_icon = _create_tray_icon(
        app=app,
        controller=controller,
        overlay=overlay,
        settings_store=settings_store,
        secret_store=secret_store,
        app_logger=app_logger,
        last_recording_store=last_recording_store,
        local_model_inventory_store=local_model_inventory_store,
        open_history_dialog=open_history_dialog,
    )
    tray_icon.show()

    _connect_tray_notifications(tray_icon, controller)
    update_checker = _TrayUpdateChecker(
        tray_icon=tray_icon, logger=logger, parent_widget=overlay
    )
    tray_icon._update_checker = update_checker
    _schedule_startup_update_check(update_checker)
    _start_dependency_check(tray_icon)
    if startup_settings.pending_model_moves:
        QtCore.QTimer.singleShot(
            _MODEL_NOTICE_FIRST_DELAY_MS,
            lambda: _show_model_notices_when_ready(
                tray_icon,
                _pending_model_notices(settings_store),
                settings_store.clear_model_notice,
            ),
        )

    def _show_unfinished_recordings() -> None:
        # Kept on the tray icon: the notice has no parent to keep it alive.
        tray_icon._unfinished_recordings_dialog = _offer_unfinished_recordings(
            last_recording_store=last_recording_store,
            history_store=history_store,
            unfinished_store=unfinished_recording_store,
            transcribe=controller.transcribe_unfinished_recording,
            language_note=controller.unfinished_recording_language_note,
            keep_dir=controller.settings.recordings_dir,
        )

    QtCore.QTimer.singleShot(0, _show_unfinished_recordings)

    # Stop new audio handoffs before the tray or Settings teardown can wait
    # on a worker. The tray's confirmation and optional wait have ended.
    app.aboutToQuit.connect(controller.begin_transcription_shutdown)
    # Arm the watchdog before teardown so a step that hangs is still bounded.
    app.aboutToQuit.connect(lambda: _arm_quit_watchdog(crash_log, logger))
    # Save work before native audio and Settings teardown can wait on drivers
    # or workers. The controller still releases the handles below.
    app.aboutToQuit.connect(controller.preserve_transcription_on_shutdown)
    # A hand-registered icon must be removed explicitly, or a dead icon
    # stays in the tray until the user hovers over it. Doing it before the
    # shutdown work below also makes it disappear immediately instead of after
    # however long stopping the runtimes takes.
    if hasattr(tray_icon, "close"):
        app.aboutToQuit.connect(tray_icon.close)
    # First of all: stop anyone from waiting for the download slot. The dialog
    # shutdown below cancels the Local tab's download and releases the slot, so
    # without this a transcriber blocked in acquire() would start a fresh
    # multi-gigabyte download on a non-daemon thread that the interpreter then
    # joins at exit — a process with no tray icon still downloading for minutes.
    app.aboutToQuit.connect(request_download_shutdown)
    app.aboutToQuit.connect(tray_icon._shutdown_settings_dialog)
    app.aboutToQuit.connect(controller.shutdown)
    # After the controller put the clipboard back: the owner window writes out
    # a transcript it still owes, which would vanish with the process.
    app.aboutToQuit.connect(text_inserter.close)
    # A floating overlay's mouse raw-input watch (docs/agents/overlay.md).
    app.aboutToQuit.connect(overlay.shutdown)
    signal_timer = _install_signal_handlers(app)

    app._tts_refs = {
        "controller": controller,
        "overlay": overlay,
        "event_filter": event_filter,
        "cancel_event_filter": cancel_event_filter,
        "show_overlay_event_filter": show_overlay_event_filter,
        "repaste_event_filter": repaste_event_filter,
        "power_resume_filter": power_resume_filter,
        "power_resume_timer": power_resume_timer,
        "tray_icon": tray_icon,
        "history_dialog_presenter": history_dialog_presenter,
        "signal_timer": signal_timer,
        "instance_lock": instance_lock,
    }

    exit_code = app.exec()
    # The interpreter joins every non-daemon thread after this, so a thread
    # that never ends keeps a process without windows or tray icon alive.
    lingering = [
        thread.name
        for thread in threading.enumerate()
        if not thread.daemon and thread is not threading.main_thread()
    ]
    logger.info("app_exec_returned code=%s non_daemon_threads=%s", exit_code, lingering)
    if crash_log is not None:
        crash_log.mark_clean_exit()
    return exit_code


# When the Settings dialog is built ahead of its first opening, and how long
# that waits again while a dictation runs.
_SETTINGS_PREBUILD_DELAY_MS = 2500


def _create_tray_icon(
    app: QtWidgets.QApplication,
    controller: DictationController,
    overlay: OverlayUI,
    settings_store: SettingsStore,
    secret_store: KeyringSecretStore,
    app_logger: AppLogger,
    last_recording_store: LastRecordingStore,
    open_history_dialog,
    local_model_inventory_store: LocalModelInventoryStore | None = None,
):
    # Windows gets a hand-registered notification icon; see win_tray_icon for
    # why QSystemTrayIcon closes the hidden-icons flyout.
    tray_icon = create_tray_icon(app, load_app_icon(), APP_DISPLAY_NAME)

    menu = QtWidgets.QMenu()

    toggle_action = menu.addAction("Toggle Dictation")
    toggle_action.triggered.connect(controller.toggle_recording)

    show_overlay_action = menu.addAction("Show overlay")
    show_overlay_action.triggered.connect(controller.bring_overlay_to_front)

    settings_action = menu.addAction("Settings")
    history_action = menu.addAction("History")
    retry_action = menu.addAction("Retry transcription")
    cancel_action = menu.addAction(TRAY_CANCEL_ACTION_LABEL)

    copy_last_action = menu.addAction("Copy transcript")
    repaste_action = menu.addAction(TRAY_REPASTE_ACTION_LABEL)
    copy_diag_action = menu.addAction("Copy diagnostics")
    check_updates_action = menu.addAction("Check for updates")

    menu.addSeparator()

    quit_action = menu.addAction("Quit")

    def recovery_work() -> tuple[int, int, bool]:
        recovery = getattr(tray_icon, "_unfinished_recordings_dialog", None)
        if recovery is None:
            return 0, 0, False
        return (
            recovery.pending_transcriptions,
            recovery.failed_transcriptions,
            recovery.has_unsaved_transcripts and recovery.isVisible(),
        )

    # The watchdog on `aboutToQuit` starts once the user confirms or the
    # requested wait finishes.
    quit_coordinator = QuitCoordinator(
        controller, app.quit, parent=menu, recovery_work=recovery_work
    )
    quit_action.triggered.connect(quit_coordinator.request)

    _active_settings_dialog: SettingsDialog | None = None
    settings_prebuild_timer = QtCore.QTimer(tray_icon)
    settings_prebuild_timer.setSingleShot(True)
    settings_prebuild_timer.setInterval(_SETTINGS_PREBUILD_DELAY_MS)

    def present_settings_dialog(dialog: SettingsDialog) -> None:
        _present_dialog(dialog)

    def create_settings_dialog() -> SettingsDialog:
        nonlocal _active_settings_dialog
        dialog = SettingsDialog(
            settings_store=settings_store,
            secret_store=secret_store,
            app_logger=app_logger,
            controller=controller,
            last_recording_store=last_recording_store,
            local_model_inventory_store=local_model_inventory_store,
        )
        # A replaced API key never reaches ``AppSettings`` -- ``has_*_key``
        # only flips when a key is added or removed -- so without this
        # connection a runtime keeps running on the previous credential.
        # The ordering that makes it work is the dialog's *emit* order (it
        # emits this signal before ``settings_changed``), not the order of
        # these two ``connect`` calls: they are different signals, so
        # connection order does not relate them.
        dialog.provider_keys_changed.connect(
            controller.invalidate_transcriber_credentials
        )
        dialog.settings_changed.connect(controller.on_settings_changed)
        dialog.settings_changed.connect(
            lambda: _restore_overlay_after_settings_save(overlay, settings_store)
        )
        dialog.audio_device_refresh_requested.connect(
            controller.request_audio_device_refresh
        )
        _active_settings_dialog = dialog
        return dialog

    def prepare_settings_dialog() -> None:
        nonlocal _active_settings_dialog
        # The build runs on the Qt thread for 2.4-3.3 s (owner's log): never
        # while a dictation runs, whose stop press, result and paste would
        # wait behind it. Opening Settings meanwhile still builds at once.
        if _active_settings_dialog is None and controller.has_active_session():
            settings_prebuild_timer.start()
            return
        if _active_settings_dialog is None:
            _active_settings_dialog = create_settings_dialog()
        if not _active_settings_dialog.isVisible():
            _active_settings_dialog.prepare_for_first_show()

    def open_settings_dialog() -> SettingsDialog:
        nonlocal _active_settings_dialog
        if _active_settings_dialog is None:
            _active_settings_dialog = create_settings_dialog()
        elif not _active_settings_dialog.isVisible():
            reloader = getattr(_active_settings_dialog, "reload_from_store", None)
            if callable(reloader):
                reloader()
        present_settings_dialog(_active_settings_dialog)
        return _active_settings_dialog

    def shutdown_settings_dialog() -> None:
        settings_prebuild_timer.stop()
        if _active_settings_dialog is None:
            return
        shutdown = getattr(_active_settings_dialog, "shutdown", None)
        if callable(shutdown):
            shutdown()

    def copy_diagnostics() -> None:
        text = app_logger.diagnostics_text()
        if not copy_text(text):
            controller.show_overlay_error(
                "Diagnostics not copied: the clipboard is in use by another program."
            )
            return
        controller.show_overlay_notice(
            f"Diagnostics copied to clipboard ({len(text.splitlines())} lines)."
        )

    def copy_last_transcript() -> None:
        if not controller.copy_last_transcript_to_clipboard():
            controller.show_overlay_error(
                "Nothing copied: there is no transcript yet, or the clipboard is "
                "in use by another program."
            )
            return
        controller.show_overlay_notice("Last transcript copied to clipboard.")

    settings_action.triggered.connect(open_settings_dialog)
    history_action.triggered.connect(open_history_dialog)
    retry_action.triggered.connect(controller.retry_last_transcription)
    cancel_action.triggered.connect(controller.cancel_current_action)
    copy_last_action.triggered.connect(copy_last_transcript)
    repaste_action.triggered.connect(controller.repaste_last_transcript)
    copy_diag_action.triggered.connect(copy_diagnostics)

    def check_for_updates_from_tray() -> None:
        checker = getattr(tray_icon, "_update_checker", None)
        if checker is None:
            checker = _TrayUpdateChecker(tray_icon=tray_icon, parent_widget=overlay)
            tray_icon._update_checker = checker
        checker.start(manual=True, action=check_updates_action)

    check_updates_action.triggered.connect(check_for_updates_from_tray)

    # One double-click on the icon arrives as Trigger, DoubleClick, Trigger
    # (0, 93 and 94 ms, measured with this app's own icon on Windows 11). The
    # first Trigger acts at once, as the notification-area guidance asks of a
    # single click (a delay of the double-click interval made it feel broken):
    # it surfaces the overlay, which is idempotent, so a double-click ends in
    # the state one click produces plus an open Settings dialog. The Trigger
    # that trails the DoubleClick is the second click's release and is dropped
    # for one double-click interval: surfacing again would raise the overlay
    # over the dialog that just opened.
    last_double_click = QtCore.QElapsedTimer()

    def on_tray_activated(reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        # First, because for a context-menu click this runs while the
        # user's own window is still in front: the native menu is about to
        # take the foreground for our hidden host window, as the
        # notification-icon contract requires, and after that there is no
        # way to find out what was there.
        controller.note_foreground_window()
        if reason == QtWidgets.QSystemTrayIcon.DoubleClick:
            last_double_click.start()
            open_settings_dialog()
            return
        if reason == QtWidgets.QSystemTrayIcon.Trigger:
            # A single left click has no other meaning here and there is no
            # main window, so use it to surface the overlay. Together with the
            # overlay's Record button this makes dictation reachable entirely
            # without a keyboard.
            interval = QtWidgets.QApplication.doubleClickInterval()
            if last_double_click.isValid() and not last_double_click.hasExpired(
                interval
            ):
                return
            controller.bring_overlay_to_front()
            return
        if reason == QtWidgets.QSystemTrayIcon.MiddleClick and bool(
            getattr(controller.settings, "tray_middle_click_toggle", True)
        ):
            controller.toggle_recording()

    tray_icon.activated.connect(on_tray_activated)
    # Also kept reachable for callers/tests that need the menu itself.
    tray_icon._context_menu = menu
    tray_icon.setContextMenu(menu)
    tray_icon._open_settings_dialog = open_settings_dialog
    tray_icon._shutdown_settings_dialog = shutdown_settings_dialog
    tray_icon._quit_coordinator = quit_coordinator
    settings_prebuild_timer.timeout.connect(prepare_settings_dialog)
    settings_prebuild_timer.start()
    return tray_icon


class _TrayUpdateChecker(QtCore.QObject):
    finished = QtCore.Signal(object, bool)

    def __init__(
        self,
        *,
        tray_icon: QtWidgets.QSystemTrayIcon,
        logger=None,
        runner=check_for_updates,
        parent_widget: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(tray_icon)
        self._tray_icon = tray_icon
        self._logger = logger
        self._runner = runner
        self._parent_widget = parent_widget
        self._active_thread: threading.Thread | None = None
        self._active_action: QtGui.QAction | None = None
        self._manual_requested_while_active = False
        self.finished.connect(self._on_finished)

    def start(
        self,
        *,
        manual: bool = False,
        action: QtGui.QAction | None = None,
    ) -> None:
        if self._active_thread is not None:
            if manual:
                self._manual_requested_while_active = True
                if action is not None:
                    self._active_action = action
                    action.setEnabled(False)
            return
        self._active_action = action
        if action is not None:
            action.setEnabled(False)

        def _run() -> None:
            try:
                result = self._runner()
            except Exception as exc:
                result = UpdateCheckResult(
                    current_version="",
                    error=f"Update check failed: {exc}",
                )
            self.finished.emit(result, manual)

        thread = threading.Thread(
            target=_run,
            name="stt_app_update_check",
            daemon=True,
        )
        self._active_thread = thread
        thread.start()

    @QtCore.Slot(object, bool)
    def _on_finished(self, result: object, manual: bool) -> None:
        manual = bool(manual or self._manual_requested_while_active)
        self._manual_requested_while_active = False
        self._active_thread = None
        if self._active_action is not None:
            self._active_action.setEnabled(True)
            self._active_action = None
        if not isinstance(result, UpdateCheckResult):
            result = UpdateCheckResult(
                current_version="",
                error="Update check returned an unexpected result.",
            )

        if result.update_available:
            # Through the spaced path every start notice takes: a balloon sent
            # while another is up replaces it, and the model notice is one.
            _show_tray_notice_when_ready(
                self._tray_icon,
                APP_DISPLAY_NAME,
                (
                    f"Update {result.latest_tag or result.latest_version} is "
                    f"available. Current version: {result.current_version}."
                ),
            )
            if manual:
                show_update_available_dialog(result, parent=self._parent_widget)
            return

        if result.error:
            if self._logger is not None:
                try:
                    self._logger.info("Update check skipped/failed: %s", result.error)
                except Exception:
                    pass
            if manual:
                show_update_status_dialog(
                    parent=self._parent_widget,
                    title="Update check failed",
                    text=result.error,
                    icon=QtWidgets.QMessageBox.Warning,
                )
            return

        if manual:
            show_update_status_dialog(
                parent=self._parent_widget,
                title="You're up to date",
                text=(
                    f"Version {result.current_version} is installed. "
                    "No newer release is available."
                ),
            )


# The notice waits for the tray icon: the notification icon can need up to
# about 17 s to be accepted after a logon race (`win_tray_icon`'s add retries),
# and a balloon sent before that is dropped with a log line, while the move it
# announces is already saved -- so the user would never hear of it.
_MODEL_NOTICE_FIRST_DELAY_MS = 2000
_MODEL_NOTICE_RETRY_MS = 1000
_MODEL_NOTICE_MAX_WAITS = 25
# Two start notices (package update, model update) are never sent closer
# together than this: Windows shows one balloon at a time and a second one sent
# while the first is up replaces it. The balloon time is Windows' own
# (`WindowsTrayIcon.showMessage` ignores `msecs`; the default `showMessage` time
# the app asks for is 10 s), so 10 s is used.
_START_NOTICE_SPACING_S = 10.0
_start_notice_not_before = 0.0


def _show_tray_notice_when_ready(
    tray_icon, title: str, notice: str, waited: int = 0, on_shown=None
) -> None:
    """Show a notice once the icon exists; retry every second until then.

    After the last wait it is sent anyway (a dropped balloon is logged by the
    tray, which is the old behaviour rather than a lost retry loop).
    `on_shown` runs right after the balloon was handed to the tray.
    """
    if waited < _MODEL_NOTICE_MAX_WAITS and not tray_icon.isVisible():
        QtCore.QTimer.singleShot(
            _MODEL_NOTICE_RETRY_MS,
            lambda: _show_tray_notice_when_ready(
                tray_icon, title, notice, waited + 1, on_shown
            ),
        )
        return
    global _start_notice_not_before
    wait_s = _start_notice_not_before - time.monotonic()
    if wait_s > 0:
        QtCore.QTimer.singleShot(
            int(wait_s * 1000) + 50,
            lambda: _show_tray_notice_when_ready(
                tray_icon, title, notice, waited, on_shown
            ),
        )
        return
    _start_notice_not_before = time.monotonic() + _START_NOTICE_SPACING_S
    _show_tray_notice(tray_icon, title, notice)
    if on_shown is not None:
        on_shown()


def _show_model_notice_when_ready(
    tray_icon,
    notice: str,
    waited: int = 0,
    on_shown=None,
    title: str = "Speech model updated",
) -> None:
    _show_tray_notice_when_ready(tray_icon, title, notice, waited, on_shown)


def _show_model_notices_when_ready(tray_icon, notices, clear) -> None:
    """Show the notices one after the other; each move is cleared once its own
    notice was handed to the tray, so a start closed between two balloons still
    owes the second one. The wait between two start notices is the existing
    spacing (`_START_NOTICE_SPACING_S`)."""
    if not notices:
        return
    (text, moves), rest = notices[0], notices[1:]

    def shown() -> None:
        clear(moves)
        _show_model_notices_when_ready(tray_icon, rest, clear)

    _show_model_notice_when_ready(
        tray_icon, text, on_shown=shown, title=model_move_notice_title(moves)
    )


def _pending_model_notices(settings_store: SettingsStore):
    """The notices of the moves still waiting, written for the disk as it is now."""
    from .transcriber.local_faster_whisper import find_cached_models

    settings = settings_store.load()
    successors = [
        move["to"]
        for move in settings.pending_model_moves
        if move["engine"] == DEFAULT_ENGINE and not is_mode_move(move)
    ]
    on_disk = bool(successors) and successors[0] in find_cached_models(
        settings.model_dir
    )
    return model_move_notices(
        settings.pending_model_moves,
        successor_on_disk=on_disk,
        offline_mode=settings.offline_mode,
    )


def _start_dependency_check(tray_icon) -> None:
    """In a source checkout, tell the user once per start when the installed
    Python packages differ from `requirements-win.txt` (see `dependency_check`).

    The lookups run on a worker thread; the notice is posted back to the GUI
    thread through a `GuiThreadReporter`, which the worker never holds a widget
    for. A frozen build and an up-to-date checkout say nothing.
    """
    receiver = _PackageNoticeReceiver(tray_icon)
    # The reporter holds its receiver weakly; the tray icon keeps it alive.
    tray_icon._package_notice_receiver = receiver
    reporter = GuiThreadReporter(receiver)

    def work() -> None:
        try:
            result = dependency_check.check_checkout_packages()
        except Exception:
            logging.getLogger(APP_LOGGER_NAME).exception("dependency_check_failed")
            return
        if result is None:
            return
        outdated, command = result
        reporter.post(
            "show", dependency_check.outdated_packages_message(outdated, command)
        )

    threading.Thread(target=work, name="stt_app_dependency_check", daemon=True).start()


class _PackageNoticeReceiver:
    """What the dependency check's worker posts to: runs on the GUI thread."""

    def __init__(self, tray_icon) -> None:
        self._tray_icon = tray_icon

    def show(self, message: str) -> None:
        _show_tray_notice_when_ready(
            self._tray_icon, "Update the Python packages", message
        )


def _show_model_notice(tray_icon, notice: str) -> None:
    """Tell the user which retired model choice this start moved to a successor.

    `SettingsStore.load` made the move and wrote it back, so this appears once.
    """
    _show_tray_notice(tray_icon, "Speech model updated", notice)


def _show_tray_notice(tray_icon, title: str, notice: str) -> None:
    tray_icon.showMessage(
        title,
        notice,
        QtWidgets.QSystemTrayIcon.Information,
        15000,
    )


def _schedule_startup_update_check(checker: _TrayUpdateChecker) -> None:
    if os.environ.get(SKIP_STARTUP_UPDATE_CHECK_ENV_VAR) == "1":
        return
    QtCore.QTimer.singleShot(5000, lambda: checker.start(manual=False))


class _HistoryDialogPresenter:
    def __init__(
        self,
        *,
        history_store: TranscriptHistoryStore,
        settings_store: SettingsStore,
        on_history_limit_changed,
        last_recording_store=None,
        controller=None,
    ) -> None:
        self._history_store = history_store
        self._settings_store = settings_store
        self._on_history_limit_changed = on_history_limit_changed
        self._last_recording_store = last_recording_store
        self._controller = controller
        self._active_dialog: HistoryDialog | None = None

    def open(self) -> HistoryDialog:
        if self._active_dialog is not None:
            # Refresh once so re-clicking History shows current entries;
            # reload(force=True) preserves selection and scroll position.
            _reload_history_dialog(self._active_dialog, force=True)
            _present_dialog(self._active_dialog)
            return self._active_dialog

        dialog = HistoryDialog(
            history_store=self._history_store,
            settings_store=self._settings_store,
            on_history_limit_changed=self._on_history_limit_changed,
            autoload=False,
            last_recording_store=self._last_recording_store,
            controller=self._controller,
            run_end_receiver=self,
        )
        dialog.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        dialog.finished.connect(lambda: self._clear_dialog(dialog))
        self._active_dialog = dialog
        _present_dialog(dialog)
        QtCore.QTimer.singleShot(0, lambda: _reload_history_dialog(dialog))
        return dialog

    def refresh_after_retranscription(self) -> None:
        """A retranscription ended: the History open now shows its entry.

        Called on the GUI thread by the run's reporter. The History it was
        started from may be closed by then and another one open, which loaded
        its list before the run saved the transcript (`HistoryDialog`).
        """
        if self._active_dialog is not None:
            _reload_history_dialog(self._active_dialog, force=True)

    def _clear_dialog(self, dialog: HistoryDialog) -> None:
        if self._active_dialog is dialog:
            self._active_dialog = None


def _present_dialog(dialog: QtWidgets.QDialog) -> None:
    if dialog.isMinimized():
        dialog.showNormal()
    elif not dialog.isVisible():
        dialog.show()
    else:
        dialog.show()
    dialog.raise_()
    dialog.activateWindow()


def _reload_history_dialog(dialog: HistoryDialog, force: bool = False) -> None:
    try:
        if dialog.isVisible():
            dialog.reload(force=force)
    except RuntimeError:
        return


def _restore_overlay_after_settings_save(
    overlay: OverlayUI,
    settings_store: SettingsStore,
) -> None:
    load = getattr(settings_store, "load_for_edit", settings_store.load)
    try:
        settings = load()
    except OSError:
        return
    overlay.set_always_on_top(settings.overlay_always_on_top)
    overlay.apply_corner_setting(settings.overlay_corner)
    # Not `ensure_compact_size`: saving settings while a transcript is on the
    # overlay used to truncate it to the compact cap and leave the overlay
    # compact under a `Done` label.
    overlay.ensure_compact_size_unless_showing_a_result()


def _restore_after_system_resume(
    controller: DictationController,
    overlay: OverlayUI,
) -> None:
    resume_handler = getattr(controller, "handle_system_resume", None)
    if callable(resume_handler):
        resume_handler()
    else:
        controller.refresh_hotkey_registration()
    overlay.restore_visibility()


def _schedule_startup_local_model_inventory_refresh(
    inventory_store: LocalModelInventoryStore,
    model_dir: str,
) -> None:
    QtCore.QTimer.singleShot(
        1500,
        lambda: _refresh_local_model_inventory_in_background(
            inventory_store,
            model_dir,
        ),
    )


def _refresh_local_model_inventory_in_background(
    inventory_store: LocalModelInventoryStore,
    model_dir: str,
) -> None:
    normalized_dir = str(model_dir or "").strip()

    def _run() -> None:
        cached = scan_cached_models_out_of_process(normalized_dir)
        if cached is None:
            return
        try:
            inventory_store.save_cached_models(normalized_dir, cached)
        except Exception:
            pass

    threading.Thread(
        target=_run,
        name="stt_app_startup_local_model_inventory",
        daemon=True,
    ).start()


def _offer_unfinished_recordings(
    *,
    last_recording_store: LastRecordingStore,
    history_store: TranscriptHistoryStore | None,
    unfinished_store: UnfinishedRecordingStore,
    transcribe,
    keep_dir: Path | str,
    language_note=None,
) -> UnfinishedRecordingsDialog | None:
    """Show the recordings an earlier session did not transcribe, if any.

    One notice for all of them: the managed last recording, when it is
    still recoverable and not in history yet, joins the recordings the last
    quit kept (`_adopt_recoverable_last_recording`). A recording whose
    transcript is already in history is not offered
    (`_without_transcribed_recordings`). Returns the open notice, which the
    caller keeps a reference to.
    """
    problems = []
    adoption_problem = _adopt_recoverable_last_recording(
        last_recording_store, history_store, unfinished_store
    )
    if adoption_problem:
        problems.append(adoption_problem)
    try:
        listed = unfinished_store.list_recordings(problems=problems)
    except OSError as exc:
        problems.append(
            f"The folder {unfinished_store.directory} could not be read: {exc}"
        )
        listed = []
    recordings = _without_transcribed_recordings(
        listed, history_store, unfinished_store
    )
    if not recordings:
        if problems:
            styled_message_box(
                icon=QtWidgets.QMessageBox.Warning,
                title="Unfinished recordings",
                text="\n\n".join(problems),
                buttons=QtWidgets.QMessageBox.Ok,
                default_button=QtWidgets.QMessageBox.Ok,
            ).exec()
        return None
    dialog = UnfinishedRecordingsDialog(
        recordings=recordings,
        store=unfinished_store,
        transcribe=transcribe,
        keep_dir=resolve_recordings_dir(
            str(keep_dir), existing_profile=last_recording_store.state_path.parent
        ),
        language_note=language_note,
        guard_recovery_audio=(
            history_store.change_recovery_audio if history_store is not None else None
        ),
    )
    if problems:
        dialog.show_problem(" ".join(problems))
    _present_dialog(dialog)
    return dialog


def _adopt_recoverable_last_recording(
    last_recording_store: LastRecordingStore,
    history_store: TranscriptHistoryStore | None,
    unfinished_store: UnfinishedRecordingStore,
) -> str:
    """Move a recoverable managed last recording into the unfinished store.

    The notice then lists it like every other one. The copy comes first; the
    slot is marked completed only once the copy exists, which deletes its
    audio when "Keep last recording after successful transcription" is off.
    A snapshot associates the audio bytes, status and ID under the store
    lock. No copy or completion can proceed based on unreadable metadata.
    Returns a problem to show, or "".
    """
    audio_path = last_recording_store.audio_path
    try:
        if not last_recording_store.has_recoverable_recording():
            return ""
        snapshot = last_recording_store.snapshot_managed_recording(audio_path)
    except OSError as exc:
        return f"The last recording could not be read ({exc}); it is at {audio_path}."
    if snapshot is None or snapshot.status not in RECOVERABLE_RECORDING_STATUSES:
        return ""
    if _last_recording_already_transcribed(
        last_recording_store, history_store, state=snapshot
    ):
        return ""
    try:
        recorded_at = _local_time(snapshot.created_at)
        if recorded_at is None:
            recorded_at = (
                datetime.fromtimestamp(audio_path.stat().st_mtime, UTC)
                .astimezone()
                .replace(tzinfo=None)
            )
        kept = unfinished_store.save(
            snapshot.audio_bytes,
            recording_id=snapshot.recording_id,
            recorded_at=recorded_at,
            language_mode=snapshot.language_mode,
            verify_existing=True,
        )
        if kept is None:
            return f"The last recording could not be copied; it is at {audio_path}."
    except (OSError, ValueError) as exc:
        return (
            f"The last recording could not be added to this list ({exc}); it is "
            f"at {audio_path}."
        )
    try:
        last_recording_store.mark_completed(expected_recording_id=snapshot.recording_id)
    except Exception:
        # The copy is kept under the same id, so the next start does not add
        # it twice; the slot stays recoverable until it can be marked.
        logging.getLogger(APP_LOGGER_NAME).exception(
            "Failed to mark the adopted last recording"
        )
    return ""


def _local_time(created_at: str) -> datetime | None:
    """A stored UTC timestamp as the user's wall clock, for display."""
    try:
        moment = datetime.fromisoformat(created_at)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone().replace(tzinfo=None)


def _without_transcribed_recordings(
    recordings: list[UnfinishedRecording],
    history_store: TranscriptHistoryStore | None,
    unfinished_store: UnfinishedRecordingStore,
) -> list[UnfinishedRecording]:
    """Leave out every recording whose transcript is already in history.

    `transcribe_unfinished_recording` deletes a file once its transcript is
    in history; a delete that failed is finished here. A transcript with a
    gap marker keeps its file on purpose (the entry points at it), so it is
    left on disk and not offered again. Only an import's entry counts
    (`transcribe_unfinished_recording` and the Import tab write mode
    "import"): a dictation entry under the same id can be a partial
    transcript (`_is_partial_transcript`), and offering a recording twice
    costs a second transcript, deleting it costs the recording. A file that
    any entry links, whatever its mode, is neither offered nor deleted: a
    dictation's gap copy whose move failed stays in this folder as the only
    audio of its entry (review 2026-11-25), and the notice's Delete or
    Transcribe would remove or move it under that entry. Readable links in a
    partial history or a backup of a locked primary still protect their audio.
    Only a complete history and an unambiguous ID authorize automated cleanup.
    When History links audio for that ID, the linked bytes must establish
    which recording the transcript belongs to.
    """
    if history_store is None:
        return recordings
    try:
        entries, can_discard = history_store.load_for_recording_recovery()
    except Exception:
        return recordings
    entries_by_id: dict[str, list[TranscriptHistoryEntry]] = {}
    linked_audio = RecoveryAudioLinks(entry.source_audio_path for entry in entries)
    for entry in entries:
        recording_id = imported_recording_id(entry)
        if can_discard and recording_id:
            entries_by_id.setdefault(recording_id, []).append(entry)
    offered = []
    for recording in recordings:
        try:
            if linked_audio.contains(recording.path):
                continue
        except OSError:
            # An uncertain path identity can never authorize startup cleanup.
            offered.append(recording)
            continue
        matching = entries_by_id.get(recording.recording_id)
        if matching is None or recording.id_conflict:
            offered.append(recording)
            continue
        try:
            with history_store.reserve_recording_audio(recording.path, recovery=True):
                verified = _history_matching_audio(matching, recording.path)
                if not verified:
                    # The stale History ID cannot decide this row's actions.
                    offered.append(replace(recording, id_conflict=True))
                elif not any(transcript_has_gap(entry.text) for entry in verified):
                    with history_store.guard_recovery_audio(recording.path):
                        unfinished_store.discard(recording)
        except RecoveryAudioLinkedError:
            continue
        except OSError:
            logging.getLogger(APP_LOGGER_NAME).exception(
                "Failed to check or delete a transcribed recording"
            )
            offered.append(recording)
    return offered


def _history_matching_audio(
    entries: list[TranscriptHistoryEntry], original: Path | bytes
) -> list[TranscriptHistoryEntry]:
    """An explicit audio link must agree with the WAV before its ID can be used."""
    linked = [entry for entry in entries if entry.source_audio_path]
    if not linked:
        return entries
    verified = []
    for entry in linked:
        try:
            path = Path(entry.source_audio_path)
            if isinstance(original, bytes):
                matches = recording_audio_matches(path, BytesIO(original))
            else:
                matches = recording_files_match(path, original)
            if matches:
                verified.append(entry)
        except (OSError, ValueError):
            continue
    if verified:
        verified.extend(
            entry
            for entry in entries
            if not entry.source_audio_path and transcript_has_gap(entry.text)
        )
    return verified


def _last_recording_already_transcribed(
    last_recording_store: LastRecordingStore,
    history_store: TranscriptHistoryStore | None,
    *,
    state=None,
) -> bool:
    """Whether the managed last recording's transcript is in History, told
    by its recording id and any linked audio. A match in complete history
    can complete the slot. A gap marker protects its audio even when only a
    partial history or the backup of a locked primary is readable.

    No id, or no entry with it, answers False, and the caller offers the
    recording in the unfinished-recordings notice: a second transcript costs
    less than a lost recording. Until 2026-11-24 a recording with no id
    match counted as transcribed when any History entry was written 0-180 s
    after the audio file's modification time -- a guess from 2026-03-29,
    when History entries began to carry the recording id and older entries
    had none. It deleted untranscribed audio: a recording stopped while the
    previous one's transcript was being written, then a crash, matched that
    other transcript by time (D5 of 2026-11-24)."""
    if history_store is None:
        return False

    current_state = state or last_recording_store.load()
    if current_state is None:
        return False

    recording_id = str(
        getattr(current_state, "recording_id", "")
        or getattr(current_state, "created_at", "")
    ).strip()
    try:
        entries, can_discard = history_store.load_for_recording_recovery()
    except OSError:
        return False
    matching = [
        entry
        for entry in entries
        if recording_id
        and str(getattr(entry, "source_recording_id", "")).strip() == recording_id
        and not _is_partial_transcript(entry)
    ]
    original = getattr(current_state, "audio_bytes", last_recording_store.audio_path)
    matching = _history_matching_audio(matching, original)
    if not matching:
        return False
    if any(transcript_has_gap(entry.text) for entry in matching):
        return True
    if not can_discard:
        return False
    if getattr(current_state, "status", "") == "failed":
        # A failed slot can hold the only audio of a fallback-language
        # transcript. Only a successful completion may release it.
        return False
    _complete_from_history(last_recording_store, matching[-1])
    return True


def _is_partial_transcript(entry) -> bool:
    """A history entry that may hold only part of its recording.

    A streaming dictation that dies writes what it heard so far under the
    recording's id (mode "streaming") and keeps the whole audio for Retry.
    Such an entry does not mean the recording was transcribed, and taking it
    for one deleted the only complete audio (review of 3ee1e23). A streaming
    dictation that finished marks its recording completed right after its
    entry, so only a crash between the two reaches these checks; its
    recording is then offered once more, which costs a second transcript.
    """
    return str(getattr(entry, "mode", "") or "").strip() == "streaming"


def _complete_from_history(last_recording_store: LastRecordingStore, entry) -> None:
    try:
        last_recording_store.mark_completed(
            expected_recording_id=entry.source_recording_id
        )
    except Exception:
        pass


def _install_signal_handlers(app: QtWidgets.QApplication) -> QtCore.QTimer:
    def _handle_signal(_signum, _frame) -> None:
        app.quit()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except Exception:
            pass

    # Keeps Python signal handling responsive while Qt event loop is running.
    timer = QtCore.QTimer()
    timer.timeout.connect(lambda: None)
    timer.start(250)
    return timer


if __name__ == "__main__":
    raise SystemExit(run())
