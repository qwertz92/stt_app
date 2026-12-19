from __future__ import annotations

import concurrent.futures
import contextlib
import logging
import math
import os
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from io import BytesIO
from pathlib import Path
from queue import Full
from typing import NamedTuple
from uuid import uuid4
from weakref import ref

from PySide6 import QtCore, QtGui

from . import audio_devices, local_runtime_support, silero_vad
from .app_paths import (
    ARCHIVED_RECORDING_NAME_RE,
    KEPT_RECORDING_NAME_RE,
    default_recordings_dir,
    resolve_recordings_dir,
)
from .audio_capture import AudioCapture, AudioCaptureError, WarmMicrophoneStream
from .audio_device_listener import (
    CHANGE_DEFAULT_DEVICE,
    CHANGE_OUTPUT,
    AudioDeviceChangeListener,
)
from .clipboard_copy import copy_text
from .clipboard_owner import RECEIPT_UNREAD
from .config import (
    AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS,
    AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS,
    AUDIO_CAPTURE_HEALTH_POLL_MS,
    AUDIO_CAPTURE_HEALTH_SUSPEND_S,
    AUDIO_CHANNELS,
    AUDIO_DEVICE_CHANGE_SETTLE_MS,
    AUDIO_NO_SIGNAL_AFTER_SOUND_S,
    AUDIO_NO_SIGNAL_HINT_S,
    AUDIO_NO_SIGNAL_LEVEL,
    AUDIO_SAMPLE_RATE,
    CONCURRENT_TRANSCRIPTION_MODE_CANCEL,
    CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
    CONCURRENT_TRANSCRIPTION_MODE_INSERT,
    DEFAULT_CANCEL_HOTKEY,
    DEFAULT_COMPLETION_BEEP_TONE,
    DEFAULT_CONCURRENT_TRANSCRIPTION_MODE,
    DEFAULT_ENGINE,
    DEFAULT_INSERT_TARGET,
    DEFAULT_LANGUAGE_MODE,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    DEFAULT_START_BEEP_TONE,
    DOC_MODELS_PATH,
    ENGINE_LABELS,
    FALLBACK_HOTKEYS,
    HOTKEY_RECLAIM_INTERVAL_MS,
    INSERT_TARGET_CURRENT_WINDOW,
    LANGUAGE_MODE_LABELS,
    LOCAL_COHERE_V2_MODEL_SIZES,
    LOCAL_GRANITE_CTC_MODEL_SIZES,
    LOCAL_INTERPRETER_HOLDING_DECODE_MODEL_SIZES,
    LOCAL_INTERPRETER_HOLDING_LOAD_MODEL_SIZES,
    LOCAL_NEMOTRON_MODEL_SIZES,
    LOCAL_ONNX_ASR_MODEL_SIZES,
    LOCAL_WEBGPU_MODEL_SIZES,
    NEVER_DOWNLOAD_LABEL,
    NODE_PACKAGES_UPDATING_TEXT,
    OVERLAY_ERROR_ACTION_INSERT,
    OVERLAY_ERROR_ACTION_NONE,
    OVERLAY_ERROR_REVEAL_MS,
    OVERLAY_NOTICE_MS,
    OVERLAY_OPACITY_MAX_PERCENT,
    OVERLAY_OPACITY_MIN_PERCENT,
    OVERLAY_RESULT_REVEAL_MS,
    OVERLAY_WARNING_CHECK_WINDOW,
    OVERLAY_WARNING_NO_SIGNAL,
    OVERLAY_WARNING_NOT_INSERTED,
    PASTE_TARGET_CHECK_TIMEOUT_MS,
    QUEUE_ROW_KIND_TRANSCRIPTION,
    QUEUE_ROW_KIND_UNDELIVERED,
    RECORDING_START_SLOW_MS,
    RECORDINGS_MAX_COUNT_UNLIMITED,
    REMOTE_BATCH_MAX_PART_SECONDS,
    RESUME_PRELOAD_DELAY_MS,
    RESUME_PRELOAD_MAX_ATTEMPTS,
    RESUME_PRELOAD_RETRY_DELAY_MS,
    RETRY_OLDER_FAILURES_MAX,
    SILERO_BATCH_MAX_SCAN_S,
    SILERO_BATCH_MIN_PROBABILITY,
    SILERO_BATCH_QUIET_SPEECH_GAIN,
    SILERO_BATCH_STOP_AFTER_SPEECH_S,
    STREAMING_ABORT_BEEP_DURATION_MS,
    STREAMING_ABORT_BEEP_HZ,
    STREAMING_ABORT_ON_FOCUS_CHANGE,
    STREAMING_BEEP_ON_ABORT,
    STREAMING_CONNECT_JOIN_TIMEOUT_S,
    STREAMING_FOCUS_POLL_MS,
    STREAMING_LIVE_INSERT_ENABLED,
    STREAMING_LIVE_INSERT_RETRY_LIMIT,
    STREAMING_OVERLAY_MAX_CHARS,
    STREAMING_PRECONNECT_BUFFER_MAX_BYTES,
    STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S,
    STREAMING_REVISION_WORD_WINDOW,
    STREAMING_STABLE_WORD_GUARD,
    TRAY_CANCEL_ACTION_LABEL,
    TRAY_REPASTE_ACTION_LABEL,
    VAD_ENERGY_THRESHOLD_MIN,
    VAD_MAX_SILENCE_MS,
    VAD_MIN_SPEECH_MS,
    VALID_START_BEEP_TONES,
    language_modes_for_selection,
    nemotron_provider_order,
    streaming_engines_phrase,
    supports_custom_vocabulary,
    supports_streaming,
)
from .hotkey import (
    TICK_COUNT_MODULUS,
    HotkeyManager,
    HotkeyRegistrationError,
    message_clock_ms,
    message_time_not_after,
    parse_hotkey,
)
from .last_recording_store import (
    SELECTED_RECORDING_UNAVAILABLE,
    SKIPPED_RECORDING_STATUS,
    LastRecordingStore,
    ManagedRecordingSnapshot,
)
from .local_model_download import (
    DownloadBytesSample,
    ModelDownloadError,
    model_download_process_error,
    model_download_process_mirror_host,
    model_download_process_progress,
    release_model_download_process,
    start_model_download_process,
    terminate_model_download_process,
)
from .model_download_coordinator import (
    ACQUIRE_JOINED,
    ModelDownloadCanceled,
    download_shutdown_requested,
    model_download_coordinator,
)
from .model_download_progress import (
    ModelDownloadSpeedTracker,
    format_model_download_progress,
)
from .overlay_ui import OverlayUI
from .own_window_focus import own_window_takes_pasted_text
from .paste_target_check import (
    VERDICT_NOT_TEXT_FIELD,
    VERDICT_UNKNOWN,
    PasteTargetCheck,
)
from .persistence import atomic_write_bytes
from .personal_corrections import apply_personal_corrections
from .settings_store import _REMOTE_MODEL_FIELDS as _ENGINE_MODEL_FIELDS
from .settings_store import _REMOTE_REGION_FIELDS as _ENGINE_REGION_FIELDS
from .settings_store import AppSettings, SettingsStore, preferred_onnx_device
from .streaming_text import (
    StreamingTextState,
    edited_append_tail,
    normalize_stream_text,
    retarget_tail,
    tail_prefix,
)
from .text_inserter import (
    KeptPaste,
    TextInserter,
    TextInsertionError,
    TextMayHaveBeenPastedError,
)
from .transcriber import create_transcriber
from .transcriber.base import (
    IncompleteStreamError,
    ModelNotCachedError,
    StreamAudioCancellation,
    TranscriptionCanceled,
    TranscriptionError,
    request_transcription_shutdown,
    transcript_has_gap,
    transcription_shutdown_requested,
)
from .transcript_history import (
    RecoveryAudioLinkedError,
    TranscriptHistoryEntry,
    TranscriptHistoryStore,
    edited_entry,
    unsaved_transcript_failure,
)
from .unfinished_recordings import (
    UnfinishedRecording,
    UnfinishedRecordingStore,
    recording_audio_matches,
    recording_files_match,
    save_kept_recording,
)
from .vad import EnergyVad, measure_peak_windowed_rms
from .window_focus import FocusSignature, Win32WindowFocusHelper, WindowFocusHelper

# A finished batch/import run that produced no text is a model miss, not
# silence. The silence gate already skipped true quiet recordings. Treat the
# empty result as a failure so Retry keeps the audio and the overlay does not
# look like the recording never happened.
_EMPTY_MODEL_TRANSCRIPT_MESSAGE = "The model returned no text for this recording."
_ALL_TEXT_REMOVED_MESSAGE = "Personal Corrections removed all text."
_STREAM_WRITE_FAILURE_MESSAGE = "The speech service failed while sending audio."
_USE_LAST_RECORDING_PATH = "Settings -> Import Audio -> Use last recording"
_UNVERIFIED_MANAGED_RECOVERY = (
    "The unfinished copy of the last recording could not be verified. "
    "Resolve the unfinished recording before importing this file."
)

# Why a transcribed file (Import, History's Retranscribe, an unfinished
# recording) is reported as failed when history refused its entry.
_TRANSCRIPT_NOT_SAVED_REASON = (
    "The transcript could not be saved to history (see the log)."
)

# The clock the capture health poll measures a suspension with; tests replace
# it. The same clock `AudioCapture` stamps its blocks with.
_health_clock = time.perf_counter

# The live overlay's line while the microphone sends digital silence
# (`AUDIO_NO_SIGNAL_LEVEL`). True whatever the cause -- muted, a dead
# endpoint, or a headset whose noise gate sends exact zeros in a pause -- so
# it claims no lost speech and gives no instruction to stop.
_NO_SOUND_LIVE_TEXT = (
    "No sound is arriving from the microphone. Check that it is not muted."
)

# What a finished recording says when the microphone sent no signal at all
# (`AUDIO_NO_SIGNAL_LEVEL`): a device problem, not a setting.
_NO_SIGNAL_TEXT = (
    "The microphone delivered no signal (digital silence): it is muted, "
    "disconnected or not working."
)

# The last-recording error for a transcript with a gap marker whose audio no
# History entry links (the copy in the recordings folder could not be written,
# or the entry could not, `_keep_audio_of_a_delivery`). The recording is kept
# rather than completed, so the stretch the marker names can still be listened
# to or transcribed again.
_GAP_KEPT_RECORDING_MESSAGE = (
    "Part of the recording returned no text; the recording was kept."
)

# The same for a fallback retry (the recorded language was not offered, so the
# transcript is in another language than the speech) whose copy of the audio
# could not be written or linked: the managed recording is the only audio left.
_LANGUAGE_FALLBACK_KEPT_RECORDING_MESSAGE = (
    "The transcript is in another language than the recording; the recording was kept."
)

# The same for an ordinary transcript that no History entry holds and whose paste
# failed: its text then exists only in memory, and the recording is the only
# other source of it.
_UNSAVED_AND_UNDELIVERED_KEPT_RECORDING_MESSAGE = (
    "The transcript was neither saved to History nor inserted; the recording was kept."
)

# A paste aimed at one of this app's own windows while its focus is in no text
# field (`own_window_focus`): refused before the clipboard is touched.
_OWN_WINDOW_WITHOUT_TEXT_FIELD_MESSAGE = (
    "The focus is in a window of this app, but not in a text field, so nothing "
    "was pasted."
)
_REPASTE_MAY_HAVE_LANDED_MESSAGE = (
    "The last transcript may already have been inserted, so it is not "
    "inserted again. Check the target window."
)

# The stages of a local model preload. They fail, progress and finish for
# entirely different reasons, and only the download has measurable progress --
# a queued preload and a running load both have none, for opposite reasons.
_PRELOAD_PHASE_QUEUED = "queued"
# How often a finished post-resume load looks again whether the user still
# reads its "Loading" line before replacing it with the idle line.
_PRELOAD_IDLE_RECHECK_MS = 1000
_PRELOAD_PHASE_DOWNLOAD = "download"
_PRELOAD_PHASE_LOAD = "load"


def _local_model_display_name(model_name: str) -> str:
    """The model's name as every picker in the app spells it.

    The overlay used to name a download by its settings id ("Downloading
    'granite-speech-5.0-470m-turboctc'"), which matches nothing the user can
    see on screen. The label table lives with the settings dialog's helpers,
    where the pickers read it; the import is inside the function so that
    module stays off the controller's own import path until a progress line
    needs a name.
    """
    from .settings_dialog_helpers import local_model_short_label

    return local_model_short_label(model_name)


def _local_model_name_and_size(model_size: str) -> tuple[str, str]:
    """The model's name as the pickers show it, and " (~1.73 GB)" or ""."""
    from .settings_dialog_helpers import approximate_model_size_text

    size = approximate_model_size_text(model_size)
    return _local_model_display_name(model_size), f" ({size})" if size else ""


def _model_missing_offline_text(model_size: str) -> str:
    """The text for a selected local model that is not on this PC while
    "Never download models" forbids fetching it: shared by the preload's failure
    and by a dictation that ran without a preload."""
    name, size = _local_model_name_and_size(model_size)
    return (
        f'{name}{size} is not on this PC, and "{NEVER_DOWNLOAD_LABEL}" is on, so '
        "nothing was downloaded. Turn it off under Settings > Models and "
        "download the model there, or choose a model that is already on this PC "
        "under Settings > Transcription. No fallback model was used."
    )


def _preload_failure_text(
    settings: AppSettings, exc: BaseException, download_error: RuntimeError | None
) -> str:
    """What the overlay shows when the selected local model could not be loaded.

    A failed download worker supplies its source reasons. Other download
    failures and offline-mode refusals get a message naming the model and
    its size. A first dictation in this state repeats the same message before
    recording. Audio recorded during a failed download goes to the Retry slot.
    """
    from .transcriber.local_faster_whisper import find_cached_models

    worker_error = (
        download_error if isinstance(download_error, ModelDownloadError) else exc
    )
    if isinstance(worker_error, ModelDownloadError):
        return f"{str(worker_error).rstrip('.')}. No fallback model was used."
    if download_error is not None:
        name, size = _local_model_name_and_size(settings.model_size)
        return (
            f"Could not download {name}{size}; it is not on this PC yet. "
            "Connect to the internet and open Settings > Models to download it, "
            "or choose a model that is already on this PC under "
            "Settings > Transcription. No fallback model was used."
        )
    if settings.offline_mode and settings.model_size not in find_cached_models(
        settings.model_dir
    ):
        return _model_missing_offline_text(settings.model_size)
    return (
        f"Selected model '{settings.model_size}' could not be loaded: {exc}. "
        "No fallback model was used. Open Settings to retry or select "
        f"another model. See {DOC_MODELS_PATH}"
    )


def _engine_display_name(engine: str) -> str:
    """The engine's name as the engine picker spells it ("OpenAI", not
    "openai")."""
    return ENGINE_LABELS.get(engine, engine)


# How much of a transcript a "Not inserted" queue row quotes, enough to tell
# the rows apart; the whole text is in history and is what the re-paste pastes.
_UNDELIVERED_PREVIEW_CHARS = 48


def _pace_ms(wait_s: float) -> int:
    """A paste-pace wait as whole milliseconds, rounded up, at least 1.

    Rounded to the microsecond first: the wait is a difference of two
    monotonic readings, and 1.1 s arrives as 1.1000000000000227, which a
    bare ceiling turns into 1101 ms.
    """
    return max(1, math.ceil(round(wait_s * 1000.0, 3)))


def _join_transcripts(texts: list[str]) -> str:
    """Join transcripts for one paste, separating them by a single space
    unless a boundary already carries whitespace."""
    joined = ""
    for text in texts:
        if not text:
            continue
        if joined and not joined[-1].isspace() and not text[0].isspace():
            joined += " "
        joined += text
    return joined


def _transcript_parts_saved(
    parts: Sequence[tuple[TranscriptHistoryEntry | None, str]],
) -> bool:
    return bool(parts) and all(entry is not None for entry, _ in parts)


class _StreamConnectFailure(NamedTuple):
    text: str
    from_runtime_callback: bool = False


class _ResolvedImport(NamedTuple):
    snapshot: ManagedRecordingSnapshot
    release_copy: bool
    archive: Path | None


@dataclass(slots=True)
class _TranscriptionJob:
    """A submitted transcription tracked for the queue and per-job insertion.

    Each recording captures its own target window so a queued transcription
    can be inserted into the window that was focused when it was recorded,
    even after the user has moved on to another recording.
    """

    token: int
    engine: str
    model: str
    mode: str
    settings: AppSettings
    target_handle: int | None
    target_signature: FocusSignature | None
    created_at: datetime = field(default_factory=datetime.now)
    # `DictationController._paste_serial` when the job's recording started
    # (a retry: when it was submitted): how many pastes had gone out by
    # then. A doubtful paste's row survives the paste of a dictation that
    # began before it (`_note_paste_went_out`). Not the submission, which
    # comes at the stop: a recording that was running when the doubt arose
    # would then count as later.
    recorded_after_paste: int = 0
    source_recording_id: str = ""
    # `DictationController._credentials_generation` when the job was
    # submitted: a key replaced since then makes a retry a different request.
    credentials_generation: int = 0
    # The language a retry's recording was made in, when the engine and model
    # the retry runs under do not offer it (`_pin_recorded_language`): the
    # transcript is then in `settings.language_mode`, not in the language
    # spoken, and its delivery keeps the audio and says so
    # (`_keep_audio_of_a_delivery`). "" for every other job.
    language_fallback_from: str = ""
    stream_incomplete_reason: str = ""
    corrections_removed_all: bool = False
    # True for the job `retry_last_transcription` submitted: it transcribes an
    # older recording again, so it is not the live session that holds back
    # the delivery of results that finish meanwhile
    # (`_should_defer_background_insertion`), and a cancel of it says so.
    is_retry: bool = False
    retry_reservation: contextlib.ExitStack | None = None
    # False for a job with no recording id -- bytes the managed store never
    # received (a retry whose retained identity is unknown, a road whose
    # persist was refused) or a slot it could not name: its terminal marks
    # leave the store alone, because the slot may hold someone else's
    # recording and the unconditional write an empty id otherwise means
    # would relabel or delete it.
    marks_last_recording: bool = True
    source_audio_path: str = ""
    # True when `_keep_audio_of_a_delivery` really wrote a copy of the audio
    # to the recordings folder (or, failing the move, the unfinished folder)
    # and `source_audio_path` is that copy. Not the same as a non-empty
    # `source_audio_path`: with "Archive every recording" the job carries the
    # archive's file from the start, and a count prunes that one.
    audio_copied: bool = False
    # True when the History write of this job's transcript was refused: no
    # entry links the audio copy (`_after_the_history_write` settles it), a
    # transcript whose audio must be kept leaves the managed recording kept,
    # and so does one whose text did not get delivered either
    # (`_mark_last_recording_completed`).
    history_refused: bool = False
    # The recording's audio from the moment its result arrived until its
    # History write was tried: the delivery retires the request audio first,
    # and a refused write must still secure the recording
    # (`_secure_audio_of_an_unsaved_transcript`).
    delivery_audio: bytes = b""
    future: object | None = None
    # The provider handshake thread, when this job finalizes a stream that may
    # still be connecting. The worker joins it before calling `stop_stream()`.
    connect_thread: object | None = None
    # Retains the provider until the handshake leaves its current call, even
    # when the finalize exits first.
    connect_done: concurrent.futures.Future[None] | None = None
    # The generation of that handshake, under which its failure is recorded
    # for this worker to consume.
    connect_generation: int = 0
    # How a non-foreground (queued/background) result is delivered:
    # "insert" -> save to history and insert into target_handle;
    # "history" -> save to history only.
    background_delivery: str = "insert"
    # When True, the worker should stop this transcription's compute as soon as
    # possible (checked cooperatively by transcribers that support it) and never
    # start it if it has not begun.
    aborting: bool = False
    insertion_deferred: bool = False
    runtime_transcriber: object | None = None
    runtime_lease: object | None = None
    stream_audio_cancellation: StreamAudioCancellation | None = None
    # A provider failure known at Cancel still needs its recording while the
    # worker and its terminal Qt signal are pending.
    keep_audio_after_cancel: bool = False
    # The partial sealed when the session's callback handoff closed. Saved
    # if the finalizer does not return text and cleared by successful delivery.
    stashed_partial: str = ""
    # The latest matching Qt delivery after Stop, until the partial is sealed.
    post_stop_partial: str = ""
    # Published before queuing the terminal signal so Quit can save the
    # finished result even if the Qt event loop cannot deliver that signal.
    final_text: str = ""
    # A rescued partial may take the Copy/Edit/re-paste target while this
    # revision is current and the overlay has no active session.
    transcript_revision_at_submission: int = 0
    # The history entry a background delivery appended for this job, so a
    # later takeover of the overlay (a failed queued paste) can move the
    # Edit target together with the text it shows.
    history_entry: TranscriptHistoryEntry | None = None
    # True once this finished result has been held back by the paste pace
    # (`_flush_deferred_background_results`): it waits only for the end of
    # the previous paste's restore window, never again for the transcription
    # that may be running by then -- it may be the foreground result itself.
    paste_paced: bool = False
    # True while the pace is the only thing holding this result back: it is
    # pasted within `CLIPBOARD_RESTORE_DELAY_S`, so the queue panel does not
    # list it and Clear queue or its Cancel cannot drop it. Cleared when a
    # recording or a window defers it again, which lists it as before.
    pace_held: bool = False
    # A paced stream tail is an append to an existing dictation. Only its
    # missing suffix goes to the document. Edits and F10 use the whole.
    stream_tail_for: str = ""
    stream_prefix: str = ""
    # The live paste still owns the clipboard if the edited tail is retired.
    stream_prefix_kept_paste: KeptPaste | None = None

    def needs_audio_for(self, text: str) -> bool:
        return bool(
            self.language_fallback_from
            or self.stream_incomplete_reason
            or transcript_has_gap(text)
        )

    def seal_stream_partial(self, published: str = "", live: str = "") -> None:
        """Move the best known partial to the job's terminal fallback."""
        self.stashed_partial = (
            published or self.stashed_partial or self.post_stop_partial or live
        )
        self.post_stop_partial = ""


@dataclass(frozen=True, slots=True)
class PendingQuitWork:
    """What a quit right now would cut short (`quit_pending_work`)."""

    # A microphone capture is open, or a start or stop is in progress.
    recording: bool = False
    # Jobs still producing a transcript: running, queued, or finalizing.
    transcribing: int = 0
    # Finished transcripts held for their paste (a window, a recording, the
    # paste pace), plus a re-paste the pace holds.
    waiting_to_insert: int = 0
    # Listed rows whose paste failed or is doubtful, plus an unsaved stream tail.
    not_inserted: int = 0
    # Failed recordings held for Retry. Quitting keeps their audio.
    failed: int = 0
    # The last paste's clipboard-restore window is still open, or its target
    # check still runs. Quitting now flushes the restore at once, and a
    # target that reads the clipboard late pastes the old clipboard instead.
    paste_settling: bool = False
    # Recovery saves straight to History and lists the transcript for
    # re-paste. Those rows did not fail to insert during a wait for quit.
    recovered_not_inserted: int = 0
    # Import and retranscription failures since startup. They are reported
    # separately because their files do not enter the dictation recovery flow.
    failed_file_transcriptions: int = 0
    # A row can include both saved and unsaved parts of a joined paste.
    unsaved_not_inserted: int = 0
    unsaved_waiting_to_insert: bool = False
    unsaved_copy_only: bool = False
    unsaved_recovery_transcripts: bool = False

    @property
    def has_unsaved_transcripts(self) -> bool:
        return (
            self.unsaved_not_inserted > 0
            or self.unsaved_waiting_to_insert
            or self.unsaved_copy_only
            or self.unsaved_recovery_transcripts
        )

    @property
    def can_wait(self) -> bool:
        """Whether a wait is not over yet."""
        return self._delivers_something or self.paste_settling

    @property
    def asks_before_quit(self) -> bool:
        # Not for a settling paste alone: that ends within
        # `CLIPBOARD_RESTORE_DELAY_S`, and quitting right after a dictation
        # is the ordinary way to end one.
        return (
            self._delivers_something
            or self.not_inserted > 0
            or self.has_unsaved_transcripts
        )

    @property
    def _delivers_something(self) -> bool:
        return self.recording or self.transcribing > 0 or self.waiting_to_insert > 0


@dataclass(frozen=True, slots=True)
class _StreamAppend:
    """The two texts a suffix check or recovery needs, even without History."""

    prefix: str
    whole: str
    # Survives edits, including when History refused the save.
    delivery: object = field(default_factory=object)


@dataclass(slots=True)
class _UndeliveredInsert:
    """A finished transcript whose paste failed or could not be confirmed.

    Kept until it is inserted or dismissed, one per failed paste, and shown
    as a row of the overlay's queue panel. The single Insert offer
    (`_insert_action_text`) held one text: a later failure replaced it, the
    next recording start cleared it, and while a transcription ran it was
    never painted at all -- with several queued results on a slow machine
    the owner noticed only later which transcripts were missing (field
    report, 2026-10-01). History may also have refused one or more parts.
    """

    # Negative, so a row's id can never be a live job's token.
    row_id: int
    text: str
    # The paste keystroke went out and only the cleanup failed: listed, but
    # never pasted again by the re-paste (no double paste).
    may_have_pasted: bool
    created_at: datetime
    # The paste reported success, but the focused element showed no caret
    # (`paste_target_check`): most likely nothing was inserted. Insertable
    # like a failed paste -- the user decides after looking at the window --
    # but never joined to failed rows by the re-paste, and dropped by the
    # paste of a later dictation (`_drop_superseded_doubtful_rows`).
    outside_text_field: bool = False
    # `_paste_serial` right after the doubtful paste; 0 for every other row.
    doubt_serial: int = 0
    # A transcript the startup notice of unfinished recordings saved: no insert
    # was ever attempted for it, so its row says so instead of "Not inserted"
    # (owner's decision 2026-10-17). Insertable like a failed paste, joined to
    # the others by the re-paste and counted by the badge.
    from_earlier_session: bool = False
    # The transcripts `text` joins, each with its history entry (or None),
    # oldest first: one for a single result, several for a coalesced paste.
    # An edit of one of those entries rewrites its part and `text`
    # (`_follow_transcript_edit`), so the re-paste pastes the edit.
    parts: tuple[tuple[TranscriptHistoryEntry | None, str], ...] = ()
    stream_append: _StreamAppend | None = None
    fallback_result: _RepasteResult | None = None
    # Other results this paste included which still have a whole fallback.
    included_results: frozenset[_RepasteResult] = frozenset()

    @property
    def history_entry(self) -> TranscriptHistoryEntry | None:
        """The row's own entry; None for a coalesced paste of several."""
        return self.parts[0][0] if len(self.parts) == 1 else None

    @property
    def saved_in_history(self) -> bool:
        return _transcript_parts_saved(self.parts)


@dataclass(eq=False, slots=True)
class _RepasteResult:
    """Identity and outcome of a repeat of a specific whole transcript."""

    may_have_pasted: bool = False
    # A joined result keeps its History parts even before a receipt lists it.
    group_parts: tuple[tuple[TranscriptHistoryEntry | None, str], ...] = ()


@dataclass(slots=True, frozen=True)
class _PasteCheck:
    """A paste that reported success, waiting for its target check.

    `paste_target_check` answers on a worker thread; until then the
    completion tone waits, and a "not a text field" verdict reports the paste
    as doubtful instead (`_report_paste_outside_text_field`).
    """

    text: str
    history_entry: TranscriptHistoryEntry | None
    created_at: datetime
    # "The transcript was" / "Recording 12:00:01 (local · base) was" /
    # "3 queued transcriptions were": the subject of the report.
    identity: str
    # A queued paste, or one made while a session owned the overlay: the
    # tray always carries its report.
    background: bool
    # The overlay's `(state, detail)` right after the paste, when that is
    # the paste's own "Done" or Idle; None when it is anything else -- a
    # queued paste paints nothing, so the overlay may hold another job's
    # finished result. A doubtful report paints only over exactly this;
    # anything newer, or None, keeps the screen and the tray carries it.
    overlay_shown: tuple[str, str] | None
    # The screen owner changes for a new result or session even when the
    # same state and detail appear again.
    overlay_owner: object
    # Whether a report painted on the overlay moves the shown transcript and
    # its Edit target to this paste, as a failed queued paste does. False
    # where the overlay already shows this text with the right pair.
    takes_shown_pair: bool
    # The window that had the foreground for the paste; a check that finds
    # another one in front answers "unknown".
    foreground: int | None
    # `_paste_serial` right after this paste. A verdict that arrives after
    # a later dictation was pasted lists no row: that paste superseded it.
    paste_serial: int
    # The capture open at the paste (an immediate-mode queued paste lands
    # mid-recording), so a recording started while the check ran can be
    # told apart from that one: the delayed tone would reach its microphone.
    capture: object | None
    # A coalesced paste's results with their entries, for the doubtful row
    # (`_UndeliveredInsert.parts`); empty for a single result.
    parts: tuple[tuple[TranscriptHistoryEntry | None, str], ...] = ()
    stream_append: _StreamAppend | None = None
    # When F10 repeats a complete stream, identify the suffix it includes
    # even if the History write failed.
    whole_delivery: object | None = None
    fallback_result: _RepasteResult | None = None
    included_results: frozenset[_RepasteResult] = frozenset()
    # The paste's transaction id while its read receipt is still to come
    # (`TextInserter.pending_receipt_id`); None when it has none.
    receipt_id: int | None = None
    # The target check's verdict once it answered, while the paste waits on
    # for that receipt; None while the check still runs.
    caret_verdict: str | None = None
    # The row a "not a text field" verdict listed, which an "unread" receipt
    # turns into a failed paste.
    doubtful_row: _UndeliveredInsert | None = None

    @property
    def saved_in_history(self) -> bool:
        if self.parts:
            return _transcript_parts_saved(self.parts)
        return self.history_entry is not None


@dataclass(slots=True, frozen=True)
class _PendingRepaste:
    """A re-paste the user asked for inside the previous paste's restore
    window, held for `_on_paste_pace_timeout` like every other paste."""

    text: str
    display_entry: object
    undelivered: tuple[_UndeliveredInsert, ...]
    offer_rows: tuple[_UndeliveredInsert, ...] = ()
    # The original F10 target can be edited or acquire a recovery row
    # before the clipboard is free, even when the overlay has moved on.
    whole_entry: TranscriptHistoryEntry | None = None
    whole_delivery: object | None = None
    fallback_result: _RepasteResult | None = None
    rowless_offer_revision: int | None = None
    # Held until the streaming dictation into the paste's window has ended
    # (`_repaste`), not by the pace; `_reset_streaming_state` lets it go.
    after_stream: bool = False
    # If an automatic paste redirects focus during a pace wait, remember
    # where it came from and which native field it selected.
    displaced_focus: tuple[FocusSignature | None, FocusSignature] | None = None
    # A whole result or rowless offer keeps its recording's time while held.
    created_at: datetime | None = None


class _TranscriberRuntimeLease:
    """Ownership of a shared or isolated transcriber runtime.

    A lease may be acquired on the Qt thread for a live stream and released by
    the finalize worker, so it deliberately uses an idempotent primitive-lock
    guard rather than thread-affine ownership.
    """

    def __init__(
        self,
        controller: DictationController,
        transcriber: object,
        *,
        owns_shared_lock: bool,
        close_on_release: bool,
        holds_interpreter: str = "",
    ) -> None:
        self.transcriber = transcriber
        self._controller = controller
        self._owns_shared_lock = owns_shared_lock
        self._close_on_release = close_on_release
        # `_runtime_holds_interpreter`'s answer for this runtime: tracked
        # from here to `release` when it is not "".
        self._holds_interpreter = holds_interpreter
        self._release_lock = threading.Lock()
        self._released = False
        if holds_interpreter:
            controller._track_interpreter_holding_lease(self, live=True)

    def release(self) -> None:
        with self._release_lock:
            if self._released:
                return
            self._released = True
        # The hand-back is in a `finally`, and that is the whole point of this
        # method. `_close_cached_transcriber` swallows `Exception` but not
        # `BaseException`, and `_released` is already True above, so a close
        # that dies used to skip `_release_transcriber_runtime` permanently:
        # `_transcriber_runtime_lock` stranded for the process lifetime, every
        # later preload and audio import blocked forever, every dictation
        # silently building its own isolated runtime, and no deferred cache
        # reset ever running. Worse, every caller reaches this from a
        # `finally` that sits *outside* its own `except BaseException` arm --
        # `_transcribe_worker`, `_finalize_stream_worker` and
        # `_preload_model_worker` all emit their terminal signal after it --
        # so the escaping exception also swallowed the signal, leaving the
        # overlay in Processing with no error and no Retry, or
        # `_streaming_recording` stuck True so every later hotkey press was
        # refused. One `finally` here fixes all four call sites.
        try:
            if self._close_on_release:
                self._controller._close_cached_transcriber(self.transcriber)
        except BaseException:
            # Logged and dropped, not re-raised. Handing the runtime back is
            # this method's contract; closing is best-effort cleanup on top of
            # it, and every caller reaches `release()` from a `finally` that
            # sits *outside* its own `except BaseException` arm --
            # `_transcribe_worker`, `_finalize_stream_worker` and
            # `_preload_model_worker` all emit their terminal signal after it.
            # So a close that raised did not merely fail to close: it swallowed
            # the terminal signal, leaving the overlay in Processing with no
            # error and no Retry for the rest of the session, or
            # `_streaming_recording` stuck True so every later hotkey press was
            # refused with "Streaming transcript is still finalizing".
            # `_close_cached_transcriber` already swallows `Exception`, so this
            # only widens an existing decision to `BaseException`.
            self._controller._logger.exception(
                "Failed to close a released transcriber runtime"
            )
        finally:
            # Guarded for the same reason the close above is, and it is not
            # theoretical: `_release_transcriber_runtime` applies the deferred
            # cache reset, which closes the *cached* transcriber through the
            # same `_close_cached_transcriber` that swallows `Exception` but
            # not `BaseException`. So the exact failure this method was
            # rewritten to survive -- a `close()` raising a `BaseException` --
            # still reached the caller by the other door, and the caller is a
            # worker that emits its terminal signal after this call.
            #
            # Nothing is stranded by swallowing it. Both the admission lock
            # and the use count are handed back inside that method's own
            # nested `finally`s, so neither can be skipped by the other
            # failing; the one remaining way the lock is not handed back is
            # `Lock.release()` itself raising, which happens only for a lock
            # that was not held. A reset that failed leaves
            # `_pending_transcriber_cache_reset` set, so the next release
            # retries it.
            try:
                self._controller._release_transcriber_runtime(
                    owns_shared_lock=self._owns_shared_lock
                )
            except BaseException:
                self._controller._logger.exception(
                    "Failed to complete a transcriber runtime release"
                )
            if self._holds_interpreter:
                self._controller._track_interpreter_holding_lease(self, live=False)

    def may_hold_interpreter(self) -> bool:
        """Whether this runtime may keep the interpreter lock right now:
        always while it decodes that way, otherwise until its model is
        loaded (a runtime that cannot say counts as not loaded)."""
        if self._holds_interpreter == _HOLDS_INTERPRETER_TO_DECODE:
            return True
        is_loaded = getattr(self.transcriber, "is_model_loaded", None)
        return not (callable(is_loaded) and is_loaded())


_HOLDS_INTERPRETER_TO_LOAD = "load"
_HOLDS_INTERPRETER_TO_DECODE = "decode"


def _settings_with_displayed_local_language(settings: AppSettings) -> AppSettings:
    """Apply the visible Auto choice while preserving a remembered language."""
    if (
        settings.engine == DEFAULT_ENGINE
        and settings.model_size in LOCAL_COHERE_V2_MODEL_SIZES
    ):
        offered = language_modes_for_selection(settings.engine, settings.model_size)
        if settings.language_mode not in offered:
            return replace(settings, language_mode=offered[0])
    return settings


def _runtime_holds_interpreter(settings: AppSettings) -> str:
    """When the runtime these settings select keeps the interpreter lock
    for long stretches: "" never, while its model loads, or while it
    decodes as well (`config.LOCAL_INTERPRETER_HOLDING_*_MODEL_SIZES`)."""
    if settings.engine != DEFAULT_ENGINE:
        return ""
    if settings.model_size in LOCAL_INTERPRETER_HOLDING_DECODE_MODEL_SIZES:
        return _HOLDS_INTERPRETER_TO_DECODE
    if settings.model_size in LOCAL_INTERPRETER_HOLDING_LOAD_MODEL_SIZES:
        return _HOLDS_INTERPRETER_TO_LOAD
    return ""


# Which provider's API key each engine reads, and therefore whose presence is
# part of that engine's runtime identity. The local engine reads none.
_ENGINE_KEY_FLAGS: dict[str, str] = {
    "assemblyai": "has_assemblyai_key",
    "openai": "has_openai_key",
    "groq": "has_groq_key",
    "deepgram": "has_deepgram_key",
    "elevenlabs": "has_elevenlabs_key",
    "azure": "has_azure_key",
    "funasr": "has_funasr_key",
    "custom": "has_custom_key",
    "speechmatics": "has_speechmatics_key",
    "mistral": "has_mistral_key",
    "meta": "has_meta_key",
    "openrouter": "has_openrouter_key",
    "soniox": "has_soniox_key",
    "gemini": "has_gemini_key",
}

# `_ENGINE_MODEL_FIELDS` and `_ENGINE_REGION_FIELDS` (imported from the
# store) say which field carries each remote engine's model and region.
# Only the selected engine's is read, so each collapses into one identity
# slot: editing the Groq model must not reload a loaded local model.


class _TranscriberIdentity(NamedTuple):
    """Named form of what ``create_transcriber`` bakes into a runtime.

    A plain tuple would do for the equality comparison this is used for, but
    the credential path also has to ask *which engine* is currently loaded, and
    reading that out of an anonymous slot is the kind of assumption that breaks
    silently when a field is inserted.

    Every field is optional and defaults to a neutral value, because the
    identity is built **per engine**: a field the selected engine never reads
    stays at its default. Without that, editing an Azure endpoint threw away a
    multi-gigabyte local model that had never heard of Azure.
    """

    engine: str
    model_size: str = ""
    model_speech_detection_enabled: bool = False
    offline_mode: bool = False
    model_dir: str = ""
    keep_onnx_model_loaded: bool = False
    local_onnx_device: str = ""
    # The device a benchmark measured as fastest for the selected model, which
    # is the device `auto` then starts with. Its own slot rather than folded
    # into `local_onnx_device`, because for the Node runtime the two reach the
    # constructor as two separate arguments.
    onnx_preferred_device: str = ""
    custom_vocabulary: str = ""
    silence_gate_threshold: float = 0.0
    # Remote engines only. One slot, because exactly one provider's model is
    # read for a given engine.
    remote_model: str = ""
    azure_endpoint: str = ""
    remote_region: str = ""
    # The custom endpoint's constructor arguments besides its model and key.
    custom_endpoint: str = ""
    custom_api_mode: str = ""
    custom_key_command: str = ""
    # Not the key itself -- keys never enter ``AppSettings``. This is whether
    # the engine has one *at all*: losing or gaining a key changes what the
    # runtime can do, while replacing one with a different value is invisible
    # here and is handled by ``provider_keys_changed``. The storage flag is
    # included because switching it off can make a stored key unreadable
    # without any key operation happening.
    has_api_key: bool = False
    allow_insecure_key_storage: bool = False
    insecure_fallback_revision: int = 0


class _ControllerExecutor(concurrent.futures.ThreadPoolExecutor):
    """Do not run work that a failed submission left in the queue."""

    def __init__(self) -> None:
        super().__init__(max_workers=1)

    def submit(self, fn, /, *args, **kwargs):
        # ThreadPoolExecutor can enqueue before starting its worker. If
        # Thread.start raises, the next submit could run a rejected upload
        # or stop a provider whose lease has already been returned.
        task = partial(fn, *args, **kwargs)
        decision = threading.Lock()
        accepted = None

        def run_if_accepted():
            with decision:
                action = accepted
            if action is not None:
                return action()
            return None

        # Publish the task only on success. A rejected queue entry keeps
        # neither the recording nor the runtime alive.
        with decision:
            future = super().submit(run_if_accepted)
            accepted = task
            return future


class DictationController(QtCore.QObject):
    vad_auto_stop_requested = QtCore.Signal(object)
    transcription_ready = QtCore.Signal(int, str)
    transcription_failed = QtCore.Signal(int, str)
    transcription_canceled = QtCore.Signal(int)
    transcription_progress = QtCore.Signal(int, str)
    transcription_partial = QtCore.Signal(object, str)
    # connect token, error text -- the token identifies the streaming session
    # the failure belongs to, so a provider that calls back after its session
    # was cancelled cannot be mistaken for the live one.
    stream_runtime_failed = QtCore.Signal(object, str)
    # generation, ok, error text -- a remote handshake finished off-thread
    stream_connect_finished = QtCore.Signal(int, bool, str)
    stream_abort_requested = QtCore.Signal(str, bool)
    model_preload_done = QtCore.Signal(int, bool, str)  # generation, success, message
    # A queued transcription failed while a newer session owns the overlay.
    background_transcription_failed = QtCore.Signal(str)
    unsaved_background_result = QtCore.Signal(int, str)
    # A queued transcription succeeded but its text could not be pasted. Without
    # this the loss was visible only in the log file.
    background_insertion_failed = QtCore.Signal(str)
    # An error raised while a recording or a transcription owns the overlay:
    # shown as a tray notification, never painted over the live session.
    busy_overlay_error = QtCore.Signal(str)
    # The user's clipboard could not be put back after a paste, even after the
    # inserter's retries. Emitted from the restore's timer thread; the queued
    # connection carries it to the tray on the Qt thread.
    clipboard_restore_failed = QtCore.Signal(str)
    # A source checkout's JavaScript packages could not be brought in step
    # with package-lock.json, and Cohere/Granite run on the previous ones.
    # Emitted once per session from the thread that starts the Node runner
    # (`local_webgpu_asr.set_node_packages_notice_handler`, wired in `main`).
    node_packages_not_updated = QtCore.Signal(str)
    # Emitted from MMDevice API worker threads; the queued connection marshals
    # the reaction onto the Qt thread.
    audio_devices_changed = QtCore.Signal(str)
    # A paste target check's answer: (check id, verdict, detail). Emitted from
    # `PasteTargetCheck`'s worker thread; the queued connection brings it to
    # the Qt thread.
    paste_target_checked = QtCore.Signal(int, str, str)
    # A paste's final read receipt: (transaction id, verdict, evidence).
    # Emitted by `TextInserter` from its restore timer's thread, or from
    # inside the next paste on the Qt thread.
    paste_receipt_ready = QtCore.Signal(int, str, str)
    history_append_trimmed = QtCore.Signal()
    imported_recording_saved = QtCore.Signal()
    # Emitted from the device-refresh worker once PortAudio re-enumerated, so
    # the overlay's microphone caption names the current default device.
    audio_devices_refreshed = QtCore.Signal()
    audio_device_refresh_missed_recording_end = QtCore.Signal()
    # A recording started while the quit window waited ("Wait and insert"):
    # the quit is called off (owner decision 2026-10-09), and the quit window
    # (`quit_dialog.QuitCoordinator`) closes.
    quit_canceled_by_recording = QtCore.Signal()
    # A recording from the startup notice was transcribed into history:
    # (text, history entry, recorded at). Emitted from the notice's worker
    # thread; the queued connection lists it on the Qt thread.
    unfinished_transcript_saved = QtCore.Signal(str, object, object)
    # A recording's microphone delivered its first block: emitted from the
    # PortAudio thread (`AudioCapture.first_audio_callback`); the queued
    # connection paints the "Speak now" that waited for it.
    capture_audio_started = QtCore.Signal()

    def __init__(
        self,
        settings_store: SettingsStore,
        hotkey_manager: HotkeyManager,
        cancel_hotkey_manager: HotkeyManager | None,
        overlay: OverlayUI,
        text_inserter: TextInserter,
        logger: logging.Logger,
        window_focus_helper: WindowFocusHelper | None = None,
        secret_store=None,
        history_store: TranscriptHistoryStore | None = None,
        last_recording_store: LastRecordingStore | None = None,
        show_overlay_hotkey_manager: HotkeyManager | None = None,
        repaste_hotkey_manager: HotkeyManager | None = None,
        paste_target_check: PasteTargetCheck | None = None,
        unfinished_recording_store: UnfinishedRecordingStore | None = None,
    ) -> None:
        super().__init__()
        self._settings_store = settings_store
        self._hotkey_manager = hotkey_manager
        self._cancel_hotkey_manager = cancel_hotkey_manager
        self._show_overlay_hotkey_manager = show_overlay_hotkey_manager
        self._repaste_hotkey_manager = repaste_hotkey_manager
        self._overlay = overlay
        self._text_inserter = text_inserter
        register_restore_failure = getattr(
            text_inserter, "set_restore_failure_handler", None
        )
        if callable(register_restore_failure):
            register_restore_failure(self.clipboard_restore_failed.emit)
        register_paste_receipt = getattr(
            text_inserter, "set_paste_receipt_handler", None
        )
        if callable(register_paste_receipt):
            register_paste_receipt(self.paste_receipt_ready.emit)
        register_offer_gate = getattr(text_inserter, "set_offer_gate", None)
        if callable(register_offer_gate):
            register_offer_gate(self._paste_may_be_announced)
        self._logger = logger
        self._window_focus_helper = window_focus_helper or Win32WindowFocusHelper()
        self._secret_store = secret_store
        self._history_store = history_store or TranscriptHistoryStore()
        self._last_recording_store = last_recording_store or LastRecordingStore()
        self._unfinished_recording_store = (
            unfinished_recording_store or UnfinishedRecordingStore()
        )
        # True while a quit waits for the pending work (`hold_for_quit`): new
        # recordings are refused, or the wait could never end.
        self._quit_hold = False
        # When each recording a job was registered for ended, by recording id,
        # so a failure kept for Retry is kept at quit under its own time.
        self._recorded_at_by_recording_id: dict[str, datetime] = {}
        # The language selection each recording was made under, by recording
        # id, written where the id is born (`_persist_last_recording_audio`).
        # Retry pins it (owner decision 2026-10-17) and a quit keeps it with
        # the recordings it writes. The retry slot holds audio and an id only,
        # and the job that recorded it is gone by the time it is retried.
        self._recorded_language_by_recording_id: dict[str, str] = {}
        # Recordings without a transcript yet that this session wrote to the
        # unfinished store before the managed slot was overwritten (D4 of
        # 2026-11-24), by recording id: deleted once the transcript is in
        # History or the user cancelled the recording
        # (`_release_secured_recording`), kept otherwise -- a crash or a quit
        # leaves them for the next start's notice.
        self._secured_recordings: dict[str, Path] = {}

        self._settings: AppSettings = self._settings_store.load()
        self._warm_up_speech_check()
        self._audio_capture: AudioCapture | None = None
        self._warm_mic_stream: WarmMicrophoneStream | None = None
        self._audio_device_listener: AudioDeviceChangeListener | None = None
        self._pending_audio_device_refresh = False
        self._microphone_release_revision = 0
        self._audio_device_refresh_lock = threading.Lock()
        self._executor = _ControllerExecutor()
        # Remote streaming finalizes get their own worker. `_executor` is
        # deliberately single-threaded so two local models never load at once,
        # but a remote finalize runs no model at all -- `stop_stream()` drains a
        # socket. Sharing the queue meant that pressing stop on an AssemblyAI or
        # Deepgram dictation left it "Processing" until an unrelated local batch
        # transcription ahead of it in the queue had finished. Still one worker,
        # so remote finalizes stay serialized among themselves.
        self._stream_finalize_executor = _ControllerExecutor()
        self._preload_executor = _ControllerExecutor()
        self._preload_future: concurrent.futures.Future | None = None
        self._preload_generation = 0
        self._preload_target_key: tuple[object, ...] | None = None
        self._preload_result_lock = threading.Lock()
        # A request stops the worker. True means the worker confirmed it
        # finished as a cancellation, which determines the terminal feedback.
        self._preload_canceled_generations: dict[int, bool] = {}
        self._preload_discard_staging_generations: set[int] = set()
        # Generations whose download is kept (the successor of a retired model is
        # still wanted) but whose load is not: `_stop_running_preload`.
        self._preload_load_skipped_generations: set[int] = set()
        # (model, model directory) of the successor download the start queued,
        # while it is queued or running; `_retirement_download_wanted`.
        self._retirement_download: tuple[str, str] | None = None
        # Generation -> the sentence about partials a canceled preload's
        # cleanup could not remove, read once by `_on_model_preload_done`.
        self._preload_cleanup_notes: dict[int, str] = {}
        self._preload_results: dict[tuple[object, ...], tuple[int, str | None]] = {}
        self._transcriber_cache_lock = threading.Lock()
        # Preload, batch inference, and a live stream may all request the cached
        # transcriber. One lease owns that shared instance; overlapping work gets
        # an isolated runtime instead of blocking the Qt thread or replacing an
        # in-use cache. A plain Lock is intentional: a streaming lease can be
        # acquired on the Qt thread and released by its finalize worker.
        self._transcriber_runtime_lock = threading.Lock()
        self._transcriber_runtime_state_lock = threading.Lock()
        self._transcriber_runtime_in_use = threading.Event()
        self._transcriber_runtime_active_count = 0
        # Live leases of a runtime that keeps the interpreter lock
        # (`_paste_may_be_announced`).
        self._interpreter_holding_leases: list[_TranscriberRuntimeLease] = []
        self._transcriber_cache_key = None
        self._transcriber_cache = None
        # Set when a settings reload happens while a lease owns the cached
        # transcriber. The owner applies the reset on release; an isolated owner
        # leaves it for the next shared-cache acquisition. Either way the
        # in-flight runtime is never closed out from under active work.
        self._pending_transcriber_cache_reset = False
        self._transcription_result_lock = threading.Lock()
        self._published_stream_partial: tuple[object, str] | None = None
        self._shutdown_started = False
        self._shutdown_teardown_started = False
        self._hotkey_registration_ok = False
        self._hotkey_notice: str | None = None
        # Which hotkey is actually registered right now. May differ from
        # settings.hotkey while another program holds the preferred one.
        self._active_hotkey: str = ""
        self._hotkey_reclaim_timer = QtCore.QTimer(self)
        self._hotkey_reclaim_timer.setInterval(HOTKEY_RECLAIM_INTERVAL_MS)
        self._hotkey_reclaim_timer.timeout.connect(self._reclaim_preferred_hotkey)
        self._cancel_hotkey_registration_ok = False
        self._cancel_hotkey_notice: str | None = None
        self._show_overlay_hotkey_registration_ok = False
        self._show_overlay_hotkey_notice: str | None = None
        self._repaste_hotkey_registration_ok = False
        self._repaste_hotkey_notice: str | None = None
        self._target_window_handle: int | None = None
        self._target_focus_signature: FocusSignature | None = None
        self._transcript_delivery_revision = 0
        # What the overlay shows and Copy/Edit act on; a property, because
        # every write of it also retires `_delivered_after_shown` below.
        self._unsaved_background_results: set[int] = set()
        self._last_transcript = ""
        # The text a background paste delivered after the shown transcript,
        # with its single history entry or None for a coalesced paste. The
        # re-paste pastes this one: it is the last text that reached a
        # window, while Copy and Edit keep the shown transcript.
        self._delivered_after_shown: (
            tuple[str, TranscriptHistoryEntry | None] | None
        ) = None
        # Finished transcripts whose paste failed or could not be confirmed,
        # oldest first; see `_UndeliveredInsert`.
        self._undelivered_inserts: list[_UndeliveredInsert] = []
        self._undelivered_row_counter = 0
        # The message the last failed `_insert_text_at_target` reported, for a
        # caller that has to carry it to the tray instead of the overlay.
        self._last_insert_error_text = ""
        # What the overlay's Insert action re-pastes: the text of the insert
        # that failed, which is not always the last transcript -- a streaming
        # finalize inserts only the tail past `committed_text`. Written by the
        # two paths that paint an Error carrying `OVERLAY_ERROR_ACTION_INSERT`,
        # cleared by a successful re-paste and by the next recording start.
        self._insert_action_text: str = ""
        self._insert_action_fallback_result: _RepasteResult | None = None
        # A new or retired offer changes its identity. An edit keeps it.
        self._insert_offer_revision = 0
        # Whether that text's insert failed *after* the paste keystroke, so
        # the offer withholds Insert. Recorded beside the offer by the paths
        # that create it: `_last_insert_may_have_pasted` below is per insert
        # attempt, and one flush pastes several queued transcripts.
        self._insert_offer_may_have_pasted = False
        # The listed rows the offer's text was built from, so the overlay's
        # Insert retires those rows and no other: two dictations with the
        # same text are two rows. Several when a re-paste of several waiting
        # rows failed and painted the offer for their joined text.
        self._insert_action_rows: tuple[_UndeliveredInsert, ...] = ()
        # The history entry the offer's text belongs to when it has no rows:
        # the dictation whose streaming tail it is, or the dictation a failed
        # re-paste pasted whole; None when not known. Edit and an edit's
        # follow-up reach a row-less offer only through it -- matched by
        # text, a failed F10 of another dictation's "okay." was taken for the
        # tail of the shown "Alles okay." (`_edit_reaches`,
        # `_follow_transcript_edit`).
        self._insert_action_entry: TranscriptHistoryEntry | None = None
        self._insert_action_append: _StreamAppend | None = None
        self._insert_action_created_at: datetime | None = None
        # The job whose result is the shown transcript, so a re-paste of it
        # can tell that this very result is still held in the paste queue.
        self._shown_transcript_token: int | None = None
        # The listed row of the shown transcript's own failed paste, so the
        # re-paste fallback refuses exactly that dictation when its keystroke
        # may have gone out, and not another one with the same text.
        self._shown_transcript_row: _UndeliveredInsert | None = None
        # Whether the last `_insert_text_at_target` call painted the Insert
        # offer, so the caller can attach the rows that failure is about.
        self._last_insert_offered = False
        # The foreground window of the last paste that reported success, for
        # its target check (`_check_paste_target`).
        self._last_insert_foreground: int | None = None
        # Counts the pastes whose keystroke went out, streaming inserts
        # included.
        self._paste_serial = 0
        # The newest dictation a paste delivered so far, as the
        # `_paste_serial` it was recorded after (`_note_paste_went_out`).
        self._newest_pasted_dictation = 0
        # `_paste_serial` when the recording in progress started; None
        # without one (`_register_transcription_job`).
        self._recording_started_after_paste: int | None = None
        # `(state, detail)` of the informational offer the painter wrote last,
        # None once a plain status or a failure replaced it. The preload
        # progress poll compares it with what the overlay shows, to tell
        # the painter's own refreshable Error from a result it must not
        # repaint.
        self._offer_painted: tuple[str, str] | None = None
        # Every visible Insert (including the initial paint and an error
        # covering it), independently of the preload poll's refresh policy.
        self._insert_button_detail: str | None = None
        self._underlying_offer_error: str | None = None
        self._last_history_entry: TranscriptHistoryEntry | None = None
        self._last_failed_wav_bytes: bytes = b""
        # The managed recording those bytes are, as the store knows it: the
        # failed job's own id, or the id `save_recording` handed back when
        # the abort roads persisted them; "" when that write failed and the
        # store's slot holds someone else's recording. A retry hands it to
        # its job, so its marks never touch the slot's current holder.
        self._last_failed_recording_id: str = ""
        # Failures the slot replaced, oldest first, as (bytes, recording id):
        # retryable once the slot's own failure is resolved
        # (`_hold_failed_audio_for_retry`, `_retire_retry_audio_delivered_by`).
        self._older_failed_audio: list[tuple[bytes, str]] = []
        # The id the store handed back on the last `_persist_last_recording_audio`
        # call, "" when nothing was written. Read by the two abort roads that
        # retain the bytes they just persisted for Retry.
        self._last_persisted_recording_id: str = ""
        self._last_transcribe_settings: AppSettings | None = None
        self._active_batch_settings: AppSettings | None = None
        self._streaming_recording = False
        # Audio captured while a remote provider is still connecting. The
        # microphone is opened first so no speech is lost; these bytes are
        # handed over in order the moment the stream is ready.
        # Set by `_insert_text_at_target` when a failure happened after the
        # paste keystroke, so the streaming retry cannot duplicate text.
        self._last_insert_may_have_pasted = False
        self._stream_preconnect_lock = threading.Lock()
        self._stream_preconnect_chunks: list[bytes] | None = None
        self._stream_preconnect_dropped = False
        self._stream_connect_generation = 0
        self._stream_connect_thread: threading.Thread | None = None
        self._stream_connect_done: concurrent.futures.Future[None] | None = None
        self._stream_connect_token: object | None = None
        # The live streaming session's identity; see `_begin_stream_connect`
        # for why this is not the same field as the connect token.
        self._stream_session_token: object | None = None
        # True between `_submit_stream_finalize` and the reset that ends the
        # session. The stop no longer retires the handshake (the buffered
        # audio still has to reach the provider), so a handshake that lands
        # afterwards reaches `_on_stream_connect_finished` with a matching
        # generation while `_streaming_recording` is still True -- and its
        # success arm would paint "Streaming active. Speak now" over
        # "Finalizing streaming transcript...".
        self._stream_finalize_pending = False
        # Error text by handshake generation, written by the connect thread
        # when the handshake or its flush fails and consumed by the finalize
        # worker after it joined that thread. While a finalize is pending the
        # failure is that worker's to report -- once, with the handshake's
        # own cause -- and not the connect signal's; see
        # `_on_stream_connect_finished`. Keyed rather than one slot, and never
        # cleared with the session: a cancel resets the session while the
        # worker is still parked in its join, and the next dictation's own
        # handshake may fail before the worker has read its record.
        self._stream_connect_failures: dict[int, _StreamConnectFailure] = {}
        self._active_stream_transcriber = None
        self._active_stream_runtime_lease: _TranscriberRuntimeLease | None = None
        self._active_stream_audio_cancellation: StreamAudioCancellation | None = None
        self._active_stream_settings: AppSettings | None = None
        self._stream_chunk_error_reported = False
        self._stream_chunk_push_failure = ""
        self._stream_abort_requested = False
        # True while another window holds focus during a live stream: the
        # session keeps recording, but nothing is pasted until it stops.
        self._stream_insertion_suspended = False
        # True while live insertion waits for an earlier result for the same
        # window (`_stream_live_insert_held`); kept to log each change once.
        self._stream_insert_held = False
        # A re-paste went into another window during the stream: its next
        # live insert waits for that paste's restore window.
        self._stream_waits_for_paste_pace = False
        self._stream_insert_ambiguous = False
        self._stream_kept_paste: KeptPaste | None = None
        self._retained_stream: tuple[TranscriptHistoryEntry, KeptPaste] | None = None
        # The finalize a stream's runtime failure left in flight
        # (`_reset_streaming_state(keep_finalize_token=...)`): it still pastes
        # the tail, so a re-paste held for the stream waits for it too.
        self._stream_kept_finalize_token: int | None = None
        # Consecutive failed live inserts in the current streaming session.
        self._stream_insert_failures = 0
        self._stream_text_state = StreamingTextState(
            stable_word_guard=STREAMING_STABLE_WORD_GUARD,
            revision_word_window=STREAMING_REVISION_WORD_WINDOW,
        )
        self._recording_start_in_progress = False
        self._cancel_recording_start_requested = False
        self._recording_stop_in_progress = False
        self._pending_toggle_after_start_count = 0
        self._pending_toggle_after_stop_count = 0
        # `message_clock_ms()` when a stop that waited for the microphone's
        # backlog returned: record-hotkey presses stamped no later were made
        # during that wait (`toggle_recording_from_hotkey`).
        self._stop_wait_ended_ms: int | None = None
        # The record hotkey's `MSG.time` while its press is being handled,
        # and, for the recording start it led to, that press time and the
        # `message_clock_ms()` at which the start began: what
        # `recording_start_timing` measures the wait from the press to the
        # running capture with (speech in it is not recorded). None for a
        # start that did not come from the hotkey.
        self._hotkey_press_ms: int | None = None
        self._start_press_ms: int | None = None
        self._start_handled_ms: int | None = None
        # The ready-to-speak text of the current capture, held until its
        # microphone is known to deliver (`_invite_speech`); None once painted.
        # Left behind by a capture that ended first, and cleared by the next
        # start: every reader also checks `_audio_capture`.
        self._speak_now_pending: str | None = None
        self._active_session_mode = "batch"
        self._focus_poll_timer = QtCore.QTimer(self)
        self._focus_poll_timer.setInterval(STREAMING_FOCUS_POLL_MS)
        self._focus_poll_timer.timeout.connect(self._on_stream_focus_poll)
        self._audio_callback_watchdog_timer = QtCore.QTimer(self)
        self._audio_callback_watchdog_timer.setSingleShot(True)
        self._audio_callback_watchdog_timer.timeout.connect(
            self._on_audio_callback_watchdog_timeout
        )
        self._audio_callback_watchdog_capture: AudioCapture | None = None
        # True once the first timeout found a stream PortAudio still runs and
        # re-armed for the hard limit (`_on_audio_callback_watchdog_timeout`).
        self._audio_callback_watchdog_extended = False
        # Mid-recording health of the running capture
        # (`_on_capture_health_tick`): a stream that stopped calling back, or
        # one that sends digital silence only.
        self._capture_health_timer = QtCore.QTimer(self)
        self._capture_health_timer.setInterval(AUDIO_CAPTURE_HEALTH_POLL_MS)
        self._capture_health_timer.timeout.connect(self._on_capture_health_tick)
        self._capture_health_capture: AudioCapture | None = None
        self._capture_health_last_tick_at = 0.0
        # Where the stall clock counts from: the arm, or the first tick after
        # the process was suspended (system sleep).
        self._capture_health_counted_from = 0.0
        # The warning the overlay shows now: "stall", "no_signal" or None.
        self._capture_warning: str | None = None
        # Audio files a queued or running transcription will read (Import,
        # History's Retranscribe), by normalized path with a count: the
        # recordings count never prunes them (`_prune_recordings`). Written
        # from the import's own thread, so under a lock.
        self._audio_files_in_use: dict[str, int] = {}
        self._audio_files_in_use_lock = threading.Lock()
        self._resolved_imports: list[_ResolvedImport] = []
        self._failed_file_transcriptions = 0
        # The capture `stop_recording` is stopping: its stop may wait for the
        # backlog of a starved callback thread, and those blocks must still
        # reach the streaming transcriber (`_on_stream_audio_chunk`).
        self._stopping_capture: AudioCapture | None = None
        self._audio_device_change_timer = QtCore.QTimer(self)
        self._audio_device_change_timer.setSingleShot(True)
        self._audio_device_change_timer.setInterval(AUDIO_DEVICE_CHANGE_SETTLE_MS)
        self._audio_device_change_timer.timeout.connect(
            self._on_audio_device_change_settled
        )
        self._preload_progress_timer = QtCore.QTimer(self)
        self._preload_progress_timer.setInterval(600)
        self._preload_progress_timer.timeout.connect(self._on_preload_progress_poll)
        # Loads a kept Cohere/Granite model again after a wake from sleep
        # closed it (`handle_system_resume`); `_resume_preload_attempts_left`
        # bounds the retries of a load the waking GPU refused, and
        # `_resume_preload_generation` names the preload it started, whose
        # failure is retried quietly instead of being reported and recorded.
        self._resume_preload_timer = QtCore.QTimer(self)
        self._resume_preload_timer.setSingleShot(True)
        self._resume_preload_timer.timeout.connect(self._run_resume_preload)
        self._resume_preload_attempts_left = 0
        self._resume_preload_generation: int | None = None
        # Flushes the results the paste pace held back, at the end of the
        # previous paste's clipboard-restore window.
        self._paste_pace_timer = QtCore.QTimer(self)
        self._paste_pace_timer.setSingleShot(True)
        self._paste_pace_timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        self._paste_pace_timer.timeout.connect(self._on_paste_pace_timeout)
        # One re-paste (tray, hotkey or the overlay's Insert) asked for while
        # the restore window was open; a later request replaces it.
        self._pending_repaste: _PendingRepaste | None = None
        # Asks after a successful paste whether the focus was a text field;
        # None (the default, and every test that does not pass one) means no
        # check: every paste is reported as before.
        self._paste_target_check = paste_target_check
        self._paste_checks: dict[int, _PasteCheck] = {}
        self._paste_check_counter = 0
        self._preload_target_model: str | None = None
        self._preload_speed_tracker = ModelDownloadSpeedTracker()
        self._preload_cancel_requested = False
        self._preload_download_process: subprocess.Popen | None = None
        self._preload_downloading_model: str | None = None
        self._preload_downloading_dir: str = ""
        # Which half of the preload is running, as (generation, phase). A
        # preload downloads first and then loads the model into memory, and the
        # two take very different amounts of time for different reasons -- an
        # ONNX/Node runtime load is minutes of work with nothing arriving on
        # disk. Reporting both as "Downloading" printed a frozen "approx. 100%"
        # for an already complete model.
        self._preload_phase: tuple[int, str] | None = None
        # The preload runtime's latest progress line, as (generation, text),
        # under `_preload_result_lock`. Only the JavaScript package update's
        # line is shown (`_preload_progress_detail`): with "Keep ONNX model
        # loaded" on, that update runs inside the startup preload.
        self._preload_runtime_note: tuple[int, str] | None = None
        self._preload_download_lock = threading.Lock()
        self._request_token_counter = 0
        self._active_request_token: int | None = None
        self._request_audio_by_token: dict[int, tuple[bytes, AppSettings]] = {}
        # In-flight transcription jobs (pending + running), insertion-ordered,
        # used for the overlay queue display, per-job target insertion, and
        # cooperative cancellation. A token is "live" while its job is present.
        self._jobs: dict[int, _TranscriptionJob] = {}
        # Counts every reported key change (`invalidate_transcriber_
        # credentials`): a replaced key is not in the settings, and a job
        # remembers the count it was submitted under, which is how a retry
        # tells whether the running one signed with the same credentials.
        self._credentials_generation = 0
        self._deferred_background_results: list[tuple[_TranscriptionJob, str]] = []
        # True while a foreground result is between clearing its session state
        # and writing its own overlay state; a background report must not paint
        # into that gap (see _report_background_insertion_failure).
        self._foreground_delivery_pending = False
        self._history_trims_lock = threading.Lock()
        self._pending_history_trims: list[TranscriptHistoryEntry] = []

        self.vad_auto_stop_requested.connect(self._stop_capture_from_vad)
        self.transcription_ready.connect(self._on_transcription_ready_result)
        self.transcription_failed.connect(self._on_transcription_failed_result)
        self.transcription_canceled.connect(self._on_transcription_canceled_result)
        self.transcription_progress.connect(self._on_transcription_progress_result)
        self.transcription_partial.connect(self._on_stream_partial_result)
        self.stream_runtime_failed.connect(self._on_stream_runtime_failed)
        self.stream_connect_finished.connect(self._on_stream_connect_finished)
        self.stream_abort_requested.connect(self._on_stream_abort_requested)
        self.model_preload_done.connect(self._on_model_preload_done)
        self.audio_devices_changed.connect(self._on_audio_devices_changed)
        self.paste_target_checked.connect(self._on_paste_target_checked)
        # Queued from the Qt thread as well: the receipt a paste settles for
        # the one before it is emitted inside that paste's own call, and a
        # report made there would paint in the middle of a delivery.
        self.paste_receipt_ready.connect(
            self._on_paste_receipt, QtCore.Qt.ConnectionType.QueuedConnection
        )
        self.imported_recording_saved.connect(self._retire_imported_failures)
        self.history_append_trimmed.connect(
            self._apply_history_trims, QtCore.Qt.ConnectionType.QueuedConnection
        )
        observe_trims = getattr(self._history_store, "set_append_trim_listener", None)
        if callable(observe_trims):
            owner = ref(self)

            def notify_trimmed(entries: tuple[TranscriptHistoryEntry, ...]) -> None:
                controller = owner()
                if controller is not None:
                    controller._queue_history_trim(entries)

            observe_trims(notify_trimmed)
        self.audio_devices_refreshed.connect(self.refresh_overlay_microphone_options)
        self.audio_device_refresh_missed_recording_end.connect(
            self._resume_missed_audio_device_refresh,
            QtCore.Qt.ConnectionType.QueuedConnection,
        )
        self.unfinished_transcript_saved.connect(self._list_unfinished_transcript)
        self.capture_audio_started.connect(self._on_capture_audio_started)

    @property
    def settings(self) -> AppSettings:
        return self._settings

    def initialize(self) -> None:
        self._start_audio_device_listener()
        self.reload_settings(re_register_hotkey=True)
        if self._settings.engine == DEFAULT_ENGINE:
            self._start_local_model_preload()
            self._start_retirement_download()
        else:
            self._preload_progress_timer.stop()
            self._preload_target_model = None
            self._preload_future = None
            self.show_idle_status()

    def begin_transcription_shutdown(self) -> None:
        """Retire live audio as soon as the application commits to quitting."""
        request_transcription_shutdown()
        self._cancel_active_stream_audio()
        for job in self._jobs.values():
            if job.stream_audio_cancellation is not None:
                job.stream_audio_cancellation.cancel()

    def preserve_transcription_on_shutdown(self) -> None:
        """Save known text and audio before stopping native handles and workers."""
        with self._transcription_result_lock:
            if self._shutdown_started:
                return
            self._shutdown_started = True
            # The stream teardown clears the token. Take a partial
            # still queued in Qt at the same cutoff as completed results.
            pending = self._published_stream_partial
            queued_partial = (
                pending[1]
                if pending and pending[0] is self._stream_session_token
                else ""
            )
        capture = self._audio_capture
        if capture is not None:
            try:
                capture.seal_for_shutdown()
            except Exception:
                self._logger.exception("Failed to seal the open capture at shutdown")
        self.begin_transcription_shutdown()
        try:
            self._save_transcripts_on_quit(normalize_stream_text(queued_partial))
        except BaseException:
            self._logger.exception("Failed to keep transcript text at shutdown")
        capture_wav = b""
        capture_language = ""
        if capture is not None:
            capture_language = self._open_recording_language()
            try:
                capture_wav = capture.take_buffered_wav()
            except Exception:
                self._logger.exception("Failed to save the open capture at shutdown")
        # Before any native closing calls or marking jobs aborting. A stuck
        # microphone driver can outlast the quit watchdog.
        try:
            self._keep_unfinished_recordings(capture_wav, capture_language)
        except BaseException:
            self._logger.exception("Failed to keep the unfinished recordings")

        # A clipboard restore can wait for another Windows program to render
        # its data. Secure dictation first, then put the clipboard back before
        # stopping drivers or workers and before exit kills the restore timer.
        self._flush_pending_clipboard_restore()

    def shutdown(self) -> None:
        if self._shutdown_teardown_started:
            return
        self._shutdown_teardown_started = True
        self.preserve_transcription_on_shutdown()
        self._release_all_global_hotkeys()
        self._focus_poll_timer.stop()
        # A paced paste still waiting is dropped with the process; its text
        # is in history like every delivered transcript.
        self._paste_pace_timer.stop()
        self._pending_repaste = None
        # A check still running answers into nothing; its paste stands.
        self._paste_checks.clear()
        if self._paste_target_check is not None:
            self._paste_target_check.close()
        self._cancel_audio_callback_watchdog()
        self._audio_device_change_timer.stop()
        listener = self._audio_device_listener
        self._audio_device_listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                self._logger.exception("Failed to stop audio device listener")
        self._preload_progress_timer.stop()
        self._preload_cancel_requested = True
        self._cancel_preload_generation(self._preload_generation)
        self._terminate_preload_download_process()
        if self._audio_capture is not None:
            try:
                self._audio_capture.stop(drain=False)
            except Exception:
                self._logger.exception("Failed to stop the open capture at shutdown")
            self._audio_capture = None
        if self._warm_mic_stream is not None:
            try:
                self._warm_mic_stream.close()
            except Exception:
                pass
            self._warm_mic_stream = None
        # Aborting keeps shutdown independent of a provider's final decode.
        self._retire_active_stream_runtime()
        self._active_stream_settings = None
        for job in list(self._jobs.values()):
            job.aborting = True
            future = job.future
            canceled_before_start = False
            if future is not None:
                try:
                    canceled_before_start = bool(future.cancel())
                except Exception:
                    canceled_before_start = False
            if canceled_before_start:
                self._release_stream_job_runtime(job, abort=True)
        self._resume_preload_timer.stop()
        self._resume_preload_attempts_left = 0
        preload_future = self._preload_future
        self._preload_future = None
        if preload_future is not None:
            try:
                preload_future.cancel()
            except Exception:
                pass
        self._active_request_token = None
        self._request_audio_by_token.clear()
        self._jobs.clear()
        self._deferred_background_results.clear()
        self._undelivered_inserts.clear()
        # Every other teardown step above carries its own guard; these did
        # not, so a failure in the first of them skipped all three executor
        # shutdowns and left the transcription, stream-finalize and preload
        # workers running past `aboutToQuit`. `BaseException`, because the
        # process is quitting either way and there is nothing left to hand the
        # interrupt to.
        try:
            self._reset_streaming_state()
        except BaseException:
            self._logger.exception("Failed to reset streaming state at shutdown")
        try:
            self._reset_transcriber_cache()
        except BaseException:
            self._logger.exception("Failed to reset the runtime cache at shutdown")
        for name, executor in (
            ("transcription", self._executor),
            ("stream finalize", self._stream_finalize_executor),
            ("preload", self._preload_executor),
        ):
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except BaseException:
                self._logger.exception("Failed to shut down the %s executor", name)

    def _save_transcripts_on_quit(self, queued: str) -> None:
        """Save completed results and known stream text without waiting or pasting."""
        pending_finalize = self._pending_streaming_job()
        live_partial = queued or self._current_streaming_partial_text()
        if self._streaming_recording and pending_finalize is None:
            # The open stream has no managed recording ID until Stop. Its
            # audio is kept separately by `_keep_unfinished_recordings`.
            self._append_transcript_history(
                live_partial,
                self._active_stream_settings or self._settings,
                "streaming",
                source_recording_id="",
            )

        for job in list(self._jobs.values()):
            if job.retry_reservation is not None:
                job.retry_reservation.close()
            if job.history_entry is not None:
                continue
            text = job.final_text
            if (
                job.corrections_removed_all
                and not job.aborting
                and not job.needs_audio_for(text)
            ):
                self._retire_retry_audio_delivered_by(job.token, job)
                self._mark_last_recording_completed(job, text)
                del self._jobs[job.token]
                continue
            if not text:
                if job.mode == "streaming":
                    if job is pending_finalize:
                        job.seal_stream_partial(queued, live_partial)
                    else:
                        job.seal_stream_partial()
                    self._save_stashed_streaming_partial(job)
                continue

            payload = self._request_audio_by_token.get(job.token)
            job.delivery_audio = payload[0] if payload is not None else b""
            needs_audio = job.needs_audio_for(text)
            if needs_audio and not job.audio_copied:
                self._keep_audio_of_a_delivery(job, archive=False)
            self._handle_background_transcription_ready(job, text)
            if job.history_entry is not None and (not needs_audio or job.audio_copied):
                # History owns this result. The worker still owns its runtime
                # cleanup, and no unfinished recovery entry is needed.
                self._retire_retry_audio_delivered_by(job.token, job)
                del self._jobs[job.token]

    def _keep_unfinished_recordings(
        self, capture_wav: bytes, capture_language: str
    ) -> None:
        """Write every recording without a transcript to the unfinished store.

        The open capture, each job still transcribing, and the failures held
        for Retry: their audio is otherwise only in memory, because the
        managed last recording holds the newest recording alone. The next
        start offers them (`main._offer_unfinished_recordings`). A job whose
        transcript is finished and only waits for its paste is not one of
        them -- its text is in history -- and neither is a job the user
        canceled before it produced a result that still needs its audio.
        One recording reached by two roads (a retry running for
        the slot's bytes) is written once. Each is written with the language
        it was made in, which the next start's transcription uses
        (`transcribe_unfinished_recording`): the recorded one where this
        process knows it, a job's own snapshot where it never named the
        recording, "" for a failure held without either.
        """
        now = datetime.now()  # noqa: DTZ005 (local wall clock, as the queue rows show it)
        candidates: list[tuple[bytes, str, datetime, str]] = []
        if capture_wav:
            candidates.append((capture_wav, "", now, capture_language))
        for job in list(self._jobs.values()):
            # A stop of the slot wrote these earlier; the user cancelled one,
            # the other's transcript is in History: neither is offered if its
            # audio is no longer needed.
            if not self._job_recording_needs_recovery(job):
                self._release_secured_recording(
                    job.source_recording_id,
                    still_needed_for_retry=self._recording_still_pending(
                        job.source_recording_id, excluding=job.token
                    ),
                )
        candidates.extend(self._recordings_without_transcript())
        seen_ids: set[str] = set()
        seen_unnamed: list[bytes] = []
        kept = failed = 0
        for wav_bytes, recording_id, recorded_at, language_mode in candidates:
            if recording_id:
                if recording_id in seen_ids:
                    continue
                seen_ids.add(recording_id)
            else:
                if any(wav_bytes == other for other in seen_unnamed):
                    continue
                seen_unnamed.append(wav_bytes)
            save_id = recording_id or uuid4().hex
            try:
                # One bounded retry covers a transient sharing violation at
                # publication. Verify the same ID in case the write did land.
                for attempt in range(2):
                    try:
                        path = self._unfinished_recording_store.save(
                            wav_bytes,
                            recording_id=save_id,
                            recorded_at=recorded_at,
                            language_mode=language_mode,
                            verify_existing=True,
                            allow_new_id_on_scan_error=True,
                        )
                        break
                    except OSError:
                        if attempt:
                            raise
            except (OSError, ValueError):
                failed += 1
                self._logger.exception(
                    "Failed to keep an unfinished recording. recording_id=%s",
                    recording_id or "n/a",
                )
                continue
            kept += path is not None
        if kept or failed:
            self._logger.info(
                "unfinished_recordings_kept count=%d failed=%d dir=%s",
                kept,
                failed,
                self._unfinished_recording_store.directory,
            )

    @staticmethod
    def _job_recording_needs_recovery(job: _TranscriptionJob) -> bool:
        if job.stashed_partial.strip() or job.keep_audio_after_cancel:
            # A rescued partial or a known failure keeps its WAV even if
            # Quit arrives before the finalizer can report it.
            return not job.audio_copied
        if not job.aborting:
            return not job.insertion_deferred or job.history_refused
        cancellation = job.stream_audio_cancellation
        if cancellation is not None and cancellation.socket_write_failed():
            return not job.audio_copied
        # Cancel ordinarily discards the recording. A worker that already
        # published a result still needs audio if History refused that result
        # or the incomplete transcript could not retain its own copy.
        return bool(
            job.final_text
            and (
                job.history_refused
                or (
                    job.history_entry is not None
                    and not job.audio_copied
                    and job.needs_audio_for(job.final_text)
                )
            )
        )

    def _recordings_without_transcript(
        self,
    ) -> list[tuple[bytes, str, datetime, str]]:
        """(audio, recording id, recorded at, language) of every recording
        this process holds in memory without a transcript in History: each
        job still transcribing (its request audio) and the failures held for
        Retry. Not a finished result waiting for its paste (its text is in
        History) or a canceled job that produced no ready result. A result
        whose History write was refused still needs its audio. Each comes
        with the language it was made in where this process knows it -- a
        retry that fell back to the selected language ran under that one
        (`_pin_recorded_language`) and the next start would pin the fallback
        for good --, a job's own selection for a recording it never named,
        "" for a failure held without either."""
        now = datetime.now()  # noqa: DTZ005 (local wall clock, as the queue rows show it)
        self._retire_imported_failures()
        found: list[tuple[bytes, str, datetime, str]] = []
        for job in self._jobs.values():
            if not self._job_recording_needs_recovery(job):
                continue
            payload = self._request_audio_by_token.get(job.token)
            if payload is not None:
                found.append(
                    (
                        payload[0],
                        job.source_recording_id,
                        job.created_at,
                        self._recorded_language_by_recording_id.get(
                            job.source_recording_id
                        )
                        or job.settings.language_mode,
                    )
                )
        for wav_bytes, recording_id in (
            (self._last_failed_wav_bytes, self._last_failed_recording_id),
            *self._older_failed_audio,
        ):
            if wav_bytes:
                found.append(
                    (
                        wav_bytes,
                        recording_id,
                        self._recorded_at_by_recording_id.get(recording_id, now),
                        self._recorded_language_by_recording_id.get(recording_id, ""),
                    )
                )
        return found

    def _secure_recordings_without_transcript(self) -> None:
        """Write every recording without a transcript to the unfinished store
        before the managed slot is overwritten (D4 of 2026-11-24).

        The slot holds one recording; a job still transcribing an older one,
        or a failure held for Retry, had its audio only in memory once the
        next recording replaced the slot, so a crash lost it. Each is written
        once per session (`_secured_recordings`); the next start's notice
        offers what a crash or a quit left, and `_release_secured_recording`
        deletes a file once its transcript is in History. A recording without
        an id (the store refused its bytes) is not written here: it never was
        in the slot, and the quit still keeps it under a fresh id. A write
        that fails leaves the audio where it was (memory and, for the slot's
        own recording, the slot until this persist) and tells the tray once:
        a crash before the transcript loses it."""
        started = time.perf_counter()
        written = 0
        failed = 0
        for (
            wav_bytes,
            recording_id,
            recorded_at,
            language,
        ) in self._recordings_without_transcript():
            if not recording_id or recording_id in self._secured_recordings:
                continue
            path = self._write_unfinished_recording(
                wav_bytes, recording_id, recorded_at, language, verify_existing=True
            )
            if path is not None:
                self._secured_recordings[recording_id] = path
                written += 1
            else:
                failed += 1
        if failed:
            self.busy_overlay_error.emit(
                f"{failed} recording(s) still waiting for a transcript could "
                f"not be saved to {self._unfinished_recording_store.directory} "
                "(see the log). They stay in memory until transcribed; a crash "
                "before then loses them."
            )
        if written:
            self._logger.info(
                "recordings_secured count=%d elapsed_ms=%.1f dir=%s",
                written,
                (time.perf_counter() - started) * 1000,
                self._unfinished_recording_store.directory,
            )

    def _write_unfinished_recording(
        self,
        wav_bytes: bytes,
        recording_id: str,
        recorded_at: datetime,
        language: str,
        *,
        verify_existing: bool = False,
    ) -> Path | None:
        """Where the unfinished store holds this recording now (a file it
        already held under the id counts), None when the write failed."""
        store = self._unfinished_recording_store
        try:
            path = store.save(
                wav_bytes,
                recording_id=recording_id,
                recorded_at=recorded_at,
                language_mode=language,
                verify_existing=verify_existing,
            )
            if path is None and not verify_existing:
                kept = store.find(recording_id)
                path = kept.path if kept is not None else None
        except (OSError, ValueError):
            self._logger.exception(
                "Failed to keep a recording without a transcript. recording_id=%s",
                recording_id,
            )
            return None
        return path

    def _release_secured_recording(
        self,
        recording_id: str,
        *,
        still_needed_for_retry: bool = False,
        linked_path: str = "",
        resolved: _ResolvedImport | None = None,
    ) -> None:
        """Delete the unfinished-store copy `_secure_recordings_without_transcript`
        wrote for this recording: its complete transcript is in History with
        no audio linked, or the user cancelled it. Kept while a failure of the
        same recording waits for Retry (`still_needed_for_retry`), and never
        deleted when it is the file History links (`linked_path`). A copy a
        gap or fallback transcript took over left this registry when it was
        taken (`_keep_audio_with_transcript`), moved or not."""
        path = self._secured_recordings.get(recording_id) if recording_id else None
        if path is None or still_needed_for_retry:
            return
        if linked_path and os.path.normcase(os.path.abspath(path)) == os.path.normcase(
            os.path.abspath(linked_path)
        ):
            del self._secured_recordings[recording_id]
            return
        try:
            with self._history_store.change_recovery_audio(path):
                if resolved is not None:
                    if not self._recovery_matches_snapshot(path, resolved.snapshot):
                        return
                    # The GUI queue may run long after the worker verified
                    # the archive. Never use a stale link to delete an original.
                    # At Quit leave it to startup instead of opening the archive.
                    if resolved.archive is not None and (
                        self._shutdown_started
                        or not self._recovery_matches_snapshot(
                            resolved.archive, resolved.snapshot
                        )
                    ):
                        return
                path.unlink(missing_ok=True)
        except (FileNotFoundError, RecoveryAudioLinkedError):
            pass
        except OSError as exc:
            # A simultaneous Import may still link this copy. The next start
            # can retire an unlinked original once its transcript is known.
            self._logger.info("recording_copy_kept path=%s reason=%s", path, exc)
            return
        del self._secured_recordings[recording_id]

    def _recording_still_pending(self, recording_id: str, *, excluding: int) -> bool:
        """Whether this recording still waits for a transcript elsewhere than
        job `excluding`: held for Retry, or another live job of it."""
        if not recording_id:
            return False
        if any(
            held_id == recording_id and wav_bytes
            for wav_bytes, held_id in (
                (self._last_failed_wav_bytes, self._last_failed_recording_id),
                *self._older_failed_audio,
            )
        ):
            return True
        return any(
            job.token != excluding
            and job.source_recording_id == recording_id
            and not job.aborting
            and not job.insertion_deferred
            for job in self._jobs.values()
        )

    def has_active_session(self) -> bool:
        """True while a recording or its foreground transcription runs: what
        a long build on the Qt thread would hold up (`main`'s Settings
        prebuild waits for it)."""
        return self._overlay_session_active()

    def quit_pending_work(self) -> PendingQuitWork:
        """What quitting now would cut short; see `PendingQuitWork`."""
        # Observe active imports first. A worker retiring before we count it
        # has already published any trims, even if Qt has not delivered them.
        with self._audio_files_in_use_lock:
            file_transcriptions = sum(self._audio_files_in_use.values())
            failed_file_transcriptions = self._failed_file_transcriptions
        self._retire_imported_failures()
        self._apply_history_trims()
        # A canceled finalize can already own text while its provider is
        # winding down. Wait lets the normal terminal callback save it.
        sealed = [
            job
            for job in self._jobs.values()
            if job.aborting
            and job.history_entry is None
            and (job.stashed_partial or job.final_text)
        ]
        live = [job for job in self._jobs.values() if not job.aborting]
        waiting = [job for job in live if job.insertion_deferred]
        # A visible, refused stream append can offer Insert without a queue
        # row. Count its missing text if the full transcript is unsaved.
        unsaved_stream_tail = (
            bool(self._insert_action_text)
            and self._insert_action_append is not None
            and self._insert_action_entry is None
            and not self._insert_action_rows
        )
        return PendingQuitWork(
            recording=(
                self._audio_capture is not None
                or self._recording_start_in_progress
                or self._recording_stop_in_progress
            ),
            transcribing=len(live) - len(waiting) + len(sealed) + file_transcriptions,
            waiting_to_insert=len(waiting) + (self._pending_repaste is not None),
            not_inserted=len(self._undelivered_inserts) + unsaved_stream_tail,
            unsaved_not_inserted=unsaved_stream_tail
            + sum(not row.saved_in_history for row in self._undelivered_inserts),
            unsaved_waiting_to_insert=any(job.history_entry is None for job in waiting),
            unsaved_copy_only=bool(sealed)
            or (self._shown_stream_partial and self._last_history_entry is None)
            or bool(self._unsaved_background_results),
            recovered_not_inserted=sum(
                row.from_earlier_session for row in self._undelivered_inserts
            ),
            failed_file_transcriptions=failed_file_transcriptions,
            failed=bool(self._last_failed_wav_bytes) + len(self._older_failed_audio),
            # A check that has answered and only waits for the read receipt
            # is covered by the pace, which lasts as long as that wait.
            paste_settling=self._paste_pace_wait_s() > 0.0
            or any(
                check.caret_verdict is None for check in self._paste_checks.values()
            ),
        )

    def hold_for_quit(self) -> None:
        """Let the pending work finish for a quit: stop the open recording,
        which is then transcribed and inserted as usual.

        Idempotent; the quit window calls it on every poll, so a capture
        that finished opening after the first call is stopped too. A new
        recording started while the hold stands calls the quit off
        (`start_recording`, `quit_canceled_by_recording`).
        """
        self._quit_hold = True
        if (
            self._audio_capture is not None
            and not self._recording_start_in_progress
            and not self._recording_stop_in_progress
        ):
            self._logger.info("quit_wait_stops_recording")
            with self._overlay_batch():
                self.stop_recording()

    def release_quit_hold(self) -> None:
        """The quit was called off: dictation works again."""
        self._quit_hold = False

    def transcribe_unfinished_recording(
        self,
        recording: UnfinishedRecording,
        progress_callback: Callable[[str], None] | None = None,
    ) -> tuple[bool, str]:
        """Transcribe a recording an earlier session left, into history only.

        Blocking: the startup notice calls it on a worker thread. Nothing is
        pasted -- the window it was dictated for is long gone -- but the
        transcript is listed as not inserted (owner's idea 2026-10-09), so
        the re-paste pastes it at the current caret when the user wants it
        (`_list_unfinished_transcript`). Once the transcript is in history
        the file is kept or deleted as the recording settings say
        (`_retain_unfinished_audio`), unless the transcript carries a gap
        marker: then it stays, like a dictation's recording with a gap
        (`_mark_last_recording_completed`), and the entry points at it; so
        does a transcript in another language than the recording (the
        recorded one was not offered). A failure keeps the file. Returns
        ``(ok, transcript or error)``.
        """
        if self._shutdown_started:
            return False, "The app is closing. The recording was kept."
        path = str(recording.path)
        if not os.path.isfile(path):
            return False, "The recording is no longer available."
        try:
            with (
                self._history_store.reserve_recovery_recording(recording.recording_id),
                self._history_store.reserve_recording_audio(
                    recording.path, recovery=True
                ),
            ):
                # The notice is modeless. A stale row may already have linked
                # audio in History, so refuse before submitting provider work.
                history_id = recording.recording_id
                if recording.id_conflict or self._recovery_id_conflicts(
                    history_id, recording.path
                ):
                    history_id = ""
                with self._history_store.guard_recovery_audio(
                    recording.path, recording_id=history_id
                ):
                    pass
                return self._transcribe_reserved_recovery(
                    recording, progress_callback, history_id=history_id
                )
        except OSError as exc:
            return False, str(exc)

    def _transcribe_reserved_recovery(
        self,
        recording: UnfinishedRecording,
        progress_callback: Callable[[str], None] | None,
        *,
        history_id: str,
    ) -> tuple[bool, str]:
        path = str(recording.path)
        settings = replace(self._settings, mode="batch")
        fell_back = False
        if recording.language_mode:
            # The Retry after a restart: the language it was made in, not the
            # selection of the moment (owner decision 2026-10-17), where the
            # engine and model selected now offer it; the startup notice names
            # the language that ran otherwise (`unfinished_recording_language_note`).
            settings, pinned = self._pin_recorded_language(
                settings, recording.language_mode, recording.recording_id
            )
            fell_back = not pinned
        try:
            text = (
                self._executor.submit(
                    self._transcribe_import_worker,
                    path,
                    settings,
                    progress_callback,
                )
                .result()
                .strip()
            )
        except Exception as exc:
            self._logger.exception("Failed to transcribe an unfinished recording")
            return False, str(exc) or type(exc).__name__
        text, reason = self._import_result(text, settings)
        if not text:
            return False, reason
        original = os.path.abspath(path)
        # A gap always keeps the original. A language fallback also needs
        # recoverable audio, with the user's archive location when enabled.
        retention = (
            contextlib.nullcontext(original)
            if transcript_has_gap(text)
            else self._retain_unfinished_audio(recording, preserve_audio=fell_back)
        )
        with retention as kept_path:
            refusal = _TRANSCRIPT_NOT_SAVED_REASON
            try:
                # This row can outlive the startup snapshot and the provider
                # call. A concurrent import may have linked the original.
                if history_id and self._recovery_id_conflicts(
                    history_id, recording.path
                ):
                    history_id = ""
                with self._history_store.guard_recovery_audio(
                    recording.path, recording_id=history_id
                ):
                    entry = self._append_transcript_history(
                        text,
                        settings,
                        "import",
                        source_recording_id=history_id,
                        source_audio_path=kept_path,
                    )
                    if entry is not None and kept_path != original:
                        try:
                            self._unfinished_recording_store.discard(recording)
                        except OSError:
                            # The next startup can retry removal of the extra original.
                            self._logger.exception(
                                "Failed to delete a transcribed recording"
                            )
            except OSError as exc:
                entry = None
                refusal = str(exc)
            if entry is None:
                if kept_path and kept_path != original:
                    try:
                        with self._history_store.change_recovery_audio(Path(kept_path)):
                            Path(kept_path).unlink(missing_ok=True)
                    except OSError:
                        self._logger.exception(
                            "Failed to remove an unlinked recording copy"
                        )
                return False, unsaved_transcript_failure(
                    f"{refusal} The recording was kept.", text
                )
            if kept_path and ARCHIVED_RECORDING_NAME_RE.fullmatch(Path(kept_path).name):
                try:
                    self._prune_recordings(
                        os.path.dirname(kept_path),
                        self._settings.recordings_max_count,
                    )
                except Exception:
                    self._logger.exception("Failed to prune the recordings archive")
        self._logger.info(
            "unfinished_recording_transcribed recording_id=%s chars=%d kept=%s",
            recording.recording_id,
            len(text),
            kept_path or "no",
        )
        self.unfinished_transcript_saved.emit(text, entry, recording.recorded_at)
        return True, text

    def unfinished_recording_language_note(
        self, recording: UnfinishedRecording
    ) -> tuple[str, str] | None:
        """What the startup notice tells about the language a transcription of
        `recording` runs in, when it is not the one the recording was made in:
        ("English", "Auto") -- the language that runs, and the recorded one the
        engine and model selected now do not offer, as the pickers spell them
        (the row reads "English in History (Auto unavailable for this model)").
        None when the recorded language is used or
        none is known. The decision is `_pin_recorded_language`'s, through
        `_language_a_retry_runs_in`; this asks it without logging a second line.
        """
        recorded = recording.language_mode
        if not recorded:
            return None
        language, recorded_offered = self._language_a_retry_runs_in(
            self._settings, recorded
        )
        if recorded_offered:
            return None
        return (
            LANGUAGE_MODE_LABELS.get(language, language),
            LANGUAGE_MODE_LABELS.get(recorded, recorded),
        )

    @QtCore.Slot(str, object, object)
    def _list_unfinished_transcript(
        self,
        text: str,
        entry: TranscriptHistoryEntry | None,
        recorded_at: datetime | None,
    ) -> None:
        """List a transcript from the startup notice as waiting to be inserted.

        A row like a failed paste's: the queue panel and the not-inserted
        count show it, the re-paste joins it with the others and retires it
        once pasted, Dismiss drops it, an edit of its entry reaches it. Its
        status reads "From earlier session", not "Not inserted": no insert
        was ever attempted for it (owner's decision 2026-10-17). Its time is
        the recording's own (local wall clock, as the file name says).
        """
        self._record_undelivered_insert(
            text,
            may_have_pasted=False,
            created_at=(
                recorded_at.astimezone()
                if recorded_at is not None
                else datetime.now().astimezone()
            ),
            history_entry=entry,
            from_earlier_session=True,
        )

    @contextlib.contextmanager
    def _retain_unfinished_audio(
        self, recording: UnfinishedRecording, *, preserve_audio: bool = False
    ):
        """Stage a copy for a History entry, leaving the original recoverable.

        An archived copy is protected from concurrent pruning until History
        accepts it. A language fallback is kept outside pruning. A failed
        copy leaves the entry pointing at the original.
        """
        original = os.path.abspath(recording.path)
        if self._settings.save_all_recordings and not preserve_audio:
            try:
                target_dir = Path(self._resolve_recordings_dir()).absolute()
                recorded_at = recording.recorded_at or datetime.fromtimestamp(  # noqa: DTZ006 (local wall clock, as archive names)
                    recording.path.stat().st_mtime
                )
                stamp = recorded_at.strftime("%Y%m%d_%H%M%S")
                counter = 0
                target = target_dir / f"recording_{stamp}_000000.wav"
                while target.exists():
                    counter += 1
                    target = target_dir / f"recording_{stamp}_{counter:06d}.wav"
            except OSError:
                self._logger.exception(
                    "Failed to name a recovered recording in the archive"
                )
                yield original
                return
            with self._audio_file_in_use(str(target)):
                try:
                    atomic_write_bytes(target, recording.path.read_bytes())
                except OSError:
                    self._logger.exception("Failed to archive a recovered recording")
                    yield original
                else:
                    yield str(target)
            return
        if self._settings.save_last_wav or self._settings.save_all_recordings:
            try:
                kept = self._unfinished_recording_store.copy_to(
                    recording, Path(self._resolve_recordings_dir())
                )
            except OSError:
                self._logger.exception("Failed to keep a recovered recording")
                yield original
            else:
                yield os.path.abspath(kept)
            return
        yield original if preserve_audio else ""

    def _flush_pending_clipboard_restore(self) -> None:
        """Put the user's clipboard back before the process goes away.

        `getattr`, because the inserter is injected and not every double
        carries the method; guarded, because nothing about a clipboard restore
        may stop a shutdown that has already started -- the clipboard can be
        held open by another program at exactly this moment.
        """
        flush = getattr(self._text_inserter, "flush_pending_restore", None)
        if not callable(flush):
            return
        try:
            flush()
        except Exception:
            self._logger.exception("Failed to flush the pending clipboard restore")

    def _invalidate_transcriber_runtime(self) -> None:
        """Drop the cached runtime, or hand the drop to whoever is using it."""
        if self._transcription_runtime_active():
            # A batch worker or an active stream still holds the cached
            # transcriber. Closing it now could break that in-flight run (e.g.
            # a keep-loaded ONNX subprocess or a live Nemotron stream). Defer the
            # reset. The active shared lease applies it during release; an
            # isolated lease leaves it for the next shared-cache acquisition.
            # Changed settings and API keys therefore take effect without
            # closing a runtime that is still executing.
            with self._transcriber_runtime_state_lock:
                self._pending_transcriber_cache_reset = True
        else:
            self._reset_transcriber_cache()

    def invalidate_transcriber_credentials(
        self,
        providers: Sequence[str] | None = None,
    ) -> None:
        """Drop the cached runtime when a key *it actually uses* changed.

        Keys are read from the secret store while a transcriber is built and
        are not part of ``AppSettings``, so ``_transcriber_identity`` cannot see
        a key that was *replaced* with a different value — only one that was
        added or removed flips a ``has_*_key`` flag. The settings dialog
        therefore reports a key change explicitly through its own signal.

        A key belongs to exactly one engine, so this must not be a blanket
        invalidation: a loaded local model reads no API key at all, and a Groq
        runtime does not care about an OpenAI key. Throwing either away would
        cost a multi-gigabyte reload for a credential it never touches.
        Selecting that provider later changes ``settings.engine``, which the
        identity does see.

        Every report is counted (``_credentials_generation``), whichever
        provider it names: a retry then knows its running predecessor was
        signed with a key that has been replaced since. Over-counting only
        allows a retry the user may not have needed to repeat.
        """
        self._credentials_generation += 1
        with self._transcriber_cache_lock:
            cached_key = self._transcriber_cache_key
        if cached_key is None:
            return
        if not isinstance(cached_key, _TranscriberIdentity):
            # Something other than an identity is cached. Rather than skip the
            # invalidation because a name lookup missed -- which would leave a
            # runtime holding a revoked key -- fall back to the safe direction.
            self._logger.warning(
                "Cached transcriber key is %s, not a runtime identity; "
                "invalidating unconditionally.",
                type(cached_key).__name__,
            )
            self._invalidate_transcriber_runtime()
            return
        loaded_engine = cached_key.engine
        if loaded_engine == DEFAULT_ENGINE:
            # A local model, which uses no credentials.
            return
        if isinstance(providers, str):
            # A bare string is iterable: {"g", "r", "o", "q"} matches no engine
            # and would silently invalidate nothing.
            providers = [providers]
        changed = {str(name) for name in providers or ()}
        if changed and loaded_engine not in changed:
            return
        self._logger.info(
            "Credentials changed for the loaded '%s' runtime; rebuilding it.",
            loaded_engine,
        )
        self._invalidate_transcriber_runtime()

    def reload_settings(
        self, re_register_hotkey: bool = True, *, require_readable: bool = False
    ) -> bool:
        previous_settings = self._settings
        load = self._settings_store.load
        if require_readable:
            load = getattr(self._settings_store, "load_for_edit", load)
        try:
            self._settings = load()
        except OSError:
            if not require_readable:
                raise
            self._logger.warning(
                "Settings are unavailable; keeping the running configuration"
            )
            return False
        setter = getattr(self._secret_store, "set_insecure_fallback_enabled", None)
        if callable(setter):
            try:
                setter(
                    bool(getattr(self._settings, "allow_insecure_key_storage", False))
                )
            except Exception:
                self._logger.exception("Failed to apply insecure key fallback setting")
        self._overlay.set_opacity_percent(self._settings.overlay_opacity_percent)
        self._overlay.set_always_on_top(
            bool(getattr(self._settings, "overlay_always_on_top", True))
        )
        self._sync_overlay_language_options()
        self.refresh_overlay_microphone_options()
        self._sync_warm_microphone_stream()
        self._warm_up_speech_check()
        # Only tear the loaded runtime down when the saved settings would build
        # a different one. Before this, *every* save closed it — overlay
        # opacity, a hotkey, the completion tone — and the preload that follows
        # reloaded a multi-gigabyte local model for a setting no transcriber
        # reads. That is the same needless reload a language change used to
        # cause, for a much larger set of settings.
        if self._transcriber_identity(previous_settings) != self._transcriber_identity(
            self._settings
        ):
            self._invalidate_transcriber_runtime()
        if re_register_hotkey:
            # A save is the one moment a combination moves between our own
            # hotkeys, so this is the path the release pass exists for.
            self._register_all_global_hotkeys()
        else:
            self._hotkey_registration_ok = True
            self._hotkey_notice = None
            self._cancel_hotkey_registration_ok = True
            self._cancel_hotkey_notice = None
            self._show_overlay_hotkey_registration_ok = True
            self._show_overlay_hotkey_notice = None
            self._repaste_hotkey_registration_ok = True
            self._repaste_hotkey_notice = None
            # The badge names the re-paste hotkey, which this reload may
            # change (`_register_all_global_hotkeys` refreshes it otherwise).
            self._update_not_inserted_badge()
        return True

    def on_settings_changed(self) -> None:
        """Reload settings after user applies changes in the settings dialog.

        Re-registers the hotkey.  When the engine is local and the saved
        settings describe a runtime that is not already loaded, triggers a
        background model preload so the first transcription is instant.
        """
        if (
            self.reload_settings(re_register_hotkey=True, require_readable=True)
            is False
        ):
            return
        if self._settings.engine == DEFAULT_ENGINE:
            if self._local_model_preload_needed(self._settings):
                self._start_local_model_preload()
            else:
                # The loaded runtime still matches the saved settings, so there
                # is nothing to load. Refresh the idle line anyway: it prints
                # the hotkey that is actually registered, which this very save
                # may have changed.
                self.show_idle_status()
        else:
            preload = self._preload_future
            self._preload_future = None
            self._preload_progress_timer.stop()
            self._preload_target_model = None
            with self._preload_result_lock:
                self._preload_phase = None
            self._cancel_preload_generation(self._preload_generation)
            self._preload_cancel_requested = False
            self._terminate_preload_download_process()
            if preload is not None and not preload.done():
                try:
                    preload.cancel()
                except Exception:
                    pass
            self.show_idle_status()

    def _overlay_session_active(self) -> bool:
        """True while the overlay belongs to a recording/transcription."""
        return (
            self._audio_capture is not None
            or self._streaming_recording
            or self._recording_start_in_progress
            or self._recording_stop_in_progress
            or self._active_request_token is not None
        )

    def show_idle_status(self) -> None:
        # Delayed callers (the preload timers) decided to return to Idle when
        # nothing was running. By the time they fire the user may have started
        # dictating, and overwriting "Listening" with "Idle" made it look as if
        # nothing was being recorded — pressing the hotkey again to "start"
        # then really stopped the running capture mid-sentence.
        if self._overlay_session_active():
            return
        # Every write below goes through `_paint_status_keeping_offer`: a
        # failed insert's text stays on screen with its Insert button through
        # a settings save, a resume and the preload's delayed return to idle.
        if not self._hotkey_registration_ok:
            self._paint_status_keeping_offer(
                "Error",
                self._hotkey_notice or "Hotkey registration failed.",
            )
            return
        if not self._cancel_hotkey_registration_ok:
            self._paint_status_keeping_offer(
                "Error",
                self._cancel_hotkey_notice or "Cancel hotkey registration failed.",
            )
            return
        if not self._show_overlay_hotkey_registration_ok:
            self._paint_status_keeping_offer(
                "Error",
                self._show_overlay_hotkey_notice
                or "Show-overlay hotkey registration failed.",
            )
            return
        if not self._repaste_hotkey_registration_ok:
            self._paint_status_keeping_offer(
                "Error",
                self._repaste_hotkey_notice or "Re-paste hotkey registration failed.",
            )
            return
        if self._preload_owns_overlay():
            # A running preload writes the status line every 600 ms. Replacing
            # it with "Idle" only produces two content swaps and two window
            # resizes before the next tick repaints the same progress.
            #
            # Below the hotkey branches on purpose: a failed registration is
            # the one thing a preload must not hide. `on_settings_changed`
            # calls this specifically to reprint a hotkey the save may have
            # changed, and gating that above the error branches swallowed it.
            # `_on_preload_progress_poll` carries the notice for the rest of
            # the preload, because it repaints this line every 600 ms.
            return

        # Show what is actually registered. The stored preference is kept even
        # while a fallback is active, so printing settings.hotkey here would
        # name a key that does nothing.
        detail = f"Hotkey: {self._active_hotkey or self._settings.hotkey}"
        if self._hotkey_notice:
            detail = f"{detail} — {self._hotkey_notice}"
        if self._settings.cancel_hotkey:
            detail = f"{detail} | Cancel: {self._settings.cancel_hotkey}"
            if self._cancel_hotkey_notice:
                detail = f"{detail} ({self._cancel_hotkey_notice})"
        show_overlay_hotkey = str(
            getattr(self._settings, "show_overlay_hotkey", "") or ""
        )
        if show_overlay_hotkey:
            detail = f"{detail} | Overlay: {show_overlay_hotkey}"
            if self._show_overlay_hotkey_notice:
                detail = f"{detail} ({self._show_overlay_hotkey_notice})"
        repaste_hotkey = str(getattr(self._settings, "repaste_hotkey", "") or "")
        if repaste_hotkey:
            detail = f"{detail} | Re-paste: {repaste_hotkey}"
            if self._repaste_hotkey_notice:
                detail = f"{detail} ({self._repaste_hotkey_notice})"
        self._paint_status_keeping_offer("Idle", detail)

    @contextlib.contextmanager
    def _overlay_batch(self):
        """Group overlay changes of one event into a single visual update.

        Most transitions touch the queue panel *and* the state text (a finished
        transcription clears its queue row and then publishes the transcript).
        Applied separately, the overlay resizes twice and briefly shows the
        previous content at the new size.
        """
        batch = getattr(self._overlay, "batched_update", None)
        if not callable(batch):
            yield
            return
        with batch():
            yield

    @QtCore.Slot()
    def toggle_recording(self) -> None:
        """Start or stop dictation (hotkey, tray and overlay entry point)."""
        with self._overlay_batch():
            self._toggle_recording()

    def toggle_recording_from_hotkey(self, message_time_ms: int) -> None:
        """The record hotkey's entry point; `message_time_ms` is its `MSG.time`.

        WM_HOTKEY is handled on the Qt thread, which a stop waiting for a
        starved microphone's backlog holds for seconds: a press made then is
        dispatched after the stop returned and would start a new recording
        the user never meant (review round 2 P2) -- most likely a second
        press because nothing seemed to happen. Such presses are dropped by
        their message time; a press after the wait toggles as usual.
        """
        ended = self._stop_wait_ended_ms
        if ended is not None:
            if message_time_not_after(message_time_ms, ended):
                self._logger.info(
                    "hotkey_press_during_stop_wait_ignored pressed_ms_before_end=%d",
                    (ended - message_time_ms) % TICK_COUNT_MODULUS,
                )
                return
            # A later press: the wait is over for good, and the wrapping
            # clock must not compare against a mark weeks old.
            self._stop_wait_ended_ms = None
        self._hotkey_press_ms = message_time_ms
        try:
            self.toggle_recording()
        finally:
            self._hotkey_press_ms = None

    def _toggle_recording(self) -> None:
        if self._recording_start_in_progress:
            self._pending_toggle_after_start_count += 1
            self._logger.info(
                "Queued hotkey toggle while recording start is in progress. "
                "pending_toggles=%s",
                self._pending_toggle_after_start_count,
            )
            return
        if self._recording_stop_in_progress:
            self._pending_toggle_after_stop_count += 1
            self._logger.info(
                "Queued hotkey toggle while recording stop is in progress. "
                "pending_toggles=%s",
                self._pending_toggle_after_stop_count,
            )
            return
        if self._audio_capture is None and self._streaming_recording:
            # Surface the overlay so this feedback is visible on the hotkey press
            # even when the overlay is floating and sitting behind other windows.
            self._overlay.reveal_temporarily()
            self._overlay.set_state(
                "Processing",
                "Streaming transcript is still finalizing. Please wait.",
            )
            return
        if self._audio_capture is None:
            self.start_recording()
        else:
            self.stop_recording()

    def start_recording(self) -> None:
        if self._recording_start_in_progress:
            self._logger.info("Ignored nested start_recording while start is active.")
            return
        if self._audio_capture is not None:
            # A recording is already active. This can happen when a queued
            # ``singleShot(0, self.start_recording)`` (from a prior stop's
            # toggle-parity drain) fires after the user already started a new
            # recording via the hotkey. Bail out instead of clobbering the
            # active capture.
            self._logger.info(
                "Ignored start_recording while a capture is already active."
            )
            return
        # Review round 3 F4: whatever started this, presses from an earlier
        # stop's wait are long dispatched; kept, the mark would weeks later
        # compare a fresh press as older on the wrapping tick count.
        self._stop_wait_ended_ms = None
        if self._audio_capture is None and self._streaming_recording:
            # Surface the overlay so this feedback is visible even when the
            # overlay is floating and sitting behind other windows.
            self._overlay.reveal_temporarily()
            self._overlay.set_state(
                "Processing",
                "Streaming transcript is still finalizing. Please wait.",
            )
            return
        if self._quit_hold:
            # The quit window waits for the pending work to end ("Wait and
            # insert"). Dictating again calls the quit off (owner decision
            # 2026-10-09; it used to be refused until "Don't quit"): the hold
            # goes first, so the window's next poll cannot stop this
            # recording, and the window closes on the signal. The note goes to
            # the tray, since this recording takes the overlay. A start
            # refused further down leaves the quit called off all the same.
            self._quit_hold = False
            self._logger.info("quit_canceled reason=recording_requested")
            self.quit_canceled_by_recording.emit()
            # Worded for the request, not the recording: a start refused
            # further down (a model still loading) calls the quit off too.
            self.busy_overlay_error.emit(
                "Quit canceled by the request to record. The app keeps "
                "running; choose Quit in the tray again to quit."
            )
        self._recording_start_in_progress = True
        self._start_press_ms = self._hotkey_press_ms
        self._start_handled_ms = message_clock_ms()
        try:
            start_target_handle = self._window_focus_helper.capture_target_window()
            start_target_signature = self._capture_target_signature(
                fallback_window=start_target_handle
            )
            self._overlay.reveal_temporarily()
            preload = self._preload_future
            preload_running = (
                preload is not None
                and not preload.done()
                and self._matching_model_preload_running(self._settings)
            )

            if (
                preload_running
                and self._settings.engine == DEFAULT_ENGINE
                and self._settings.mode == "streaming"
            ):
                self._refuse_recording_start(
                    f"Model is still {self._preload_phase_word()}. Streaming "
                    "starts after the selected model is ready."
                )
                return

            preload_failure = self._model_preload_failure(self._settings)
            if preload_failure is not None:
                self._refuse_recording_start(preload_failure)
                return
            # Check if the selected engine supports streaming mode.
            if self._settings.mode == "streaming" and not supports_streaming(
                self._settings.engine,
                self._settings.model_size,
            ):
                if self._settings.engine == DEFAULT_ENGINE:
                    # Any batch-only *local* model, not just the ONNX/WebGPU
                    # ones: Parakeet is batch-only too and fell
                    # into the branch below, which told a user who is already
                    # on the local engine to "use local".
                    # Named as the pickers name it: the raw settings id
                    # matched nothing on screen.
                    name = _local_model_display_name(self._settings.model_size)
                    detail = (
                        f"Streaming is not available for the local model "
                        f"{name}. In Settings > Transcription, set Mode to "
                        f"Batch or pick {streaming_engines_phrase()}."
                    )
                else:
                    name = (
                        "the custom endpoint"
                        if self._settings.engine == "custom"
                        else _engine_display_name(self._settings.engine)
                    )
                    detail = (
                        f"Streaming is not available for {name}. In Settings > "
                        "Transcription, set Mode to Batch or pick "
                        f"{streaming_engines_phrase()}."
                    )
                self._refuse_recording_start(detail)
                return

            # Past every refusal: this dictation now takes the overlay, and
            # with it retires the previous Error state's Insert offer. Cleared
            # at the top of this method it went with every *refused* start
            # too (see `_refuse_recording_start`).
            self._retire_insert_offer()
            self._shown_owner = object()
            # Do not invite the user to speak until the microphone delivers
            # (`_invite_speech`). Opening a cold device (or a remote streaming
            # session) can take seconds on a locked-down machine, and audio
            # spoken before the capture runs is irretrievably lost.
            self._speak_now_pending = None
            self._set_listening_overlay(
                "Starting dictation. Please wait for the 'Speak now' message.",
                starting=True,
            )
            QtCore.QCoreApplication.processEvents(
                QtCore.QEventLoop.ExcludeUserInputEvents,
                25,
            )
            if self._cancel_recording_start_requested or self._shutdown_started:
                return
            # Qt can settle pending stylesheet/layout work while events drain.
            self._overlay.ensure_compact_size()

            # Taken here, not at the stop where the job is submitted
            # (`_TranscriptionJob.recorded_after_paste`).
            self._recording_started_after_paste = self._paste_serial
            self._target_window_handle = start_target_handle
            self._target_focus_signature = start_target_signature
            if start_target_handle:
                try:
                    current_window = self._current_foreground_window()
                    if current_window not in {None, start_target_handle}:
                        self._window_focus_helper.restore_target_window(
                            start_target_handle
                        )
                except Exception:
                    self._logger.exception(
                        "Failed to restore recording target after pending events"
                    )
            if self._settings.mode == "streaming":
                self._start_streaming_recording()
            else:
                self._start_batch_recording(
                    replace(self._settings),
                    waiting_for_model=preload_running,
                    preload_phase_word=self._preload_phase_word(),
                )
            if (
                self._audio_capture is not None
                and not self._cancel_recording_start_requested
            ):
                # The microphone is open: only now does this recording take
                # the place of the transcriptions in flight. Applied at the top
                # of this method it met every refused start (a model still
                # loading, streaming unavailable) and every failed microphone
                # open too, demoting or stopping jobs for a recording that
                # never began. Both starters set the capture only on success
                # and leave it None otherwise.
                self._apply_concurrent_mode_to_jobs_in_flight()
        finally:
            self._start_press_ms = None
            self._start_handled_ms = None
            cancel_start = self._cancel_recording_start_requested
            self._cancel_recording_start_requested = False
            pending_toggles = self._pending_toggle_after_start_count
            self._pending_toggle_after_start_count = 0
            self._recording_start_in_progress = False
            if cancel_start and not self._shutdown_started:
                if self._audio_capture is not None:
                    self.cancel_current_action()
                else:
                    self._paint_status_keeping_offer("Done", "Recording canceled.")
            self._flush_deferred_background_results()
            if self._audio_capture is None:
                self._recording_released_microphone()
            if (
                not cancel_start
                and pending_toggles % 2 == 1
                and self._audio_capture is not None
            ):
                self._logger.info(
                    "Applying queued hotkey stop after recording start completed."
                )
                QtCore.QTimer.singleShot(0, self.stop_recording)

    def _set_listening_overlay(self, detail: str, *, starting: bool = False) -> None:
        self._overlay.set_state("Listening", detail, compact=True, starting=starting)
        self._overlay.ensure_compact_size()

    def _invite_speech(self, detail: str) -> None:
        """Paint the ready-to-speak `detail` once the microphone delivers.

        "Speak now" in green claims that what is said from now on is
        recorded, which `capture.start()` returning does not prove: a cold
        stream's first block came 103-175 ms later on HomeBase, a device that
        starts late or a starved callback thread sends nothing for seconds,
        and a warm stream silent at the attach is stalled or dead (owner
        report 2026-10-23: first words missing while he believed the overlay
        was green). So the text waits, under "Starting", until
        `AudioCapture.is_delivering_audio` holds -- at once for a warm stream
        that was delivering at the attach -- and the capture's first block
        (`_on_capture_audio_started`) paints it. A later text for the same
        start (the handshake's completion) replaces the one held. Nothing is
        painted without a capture: nothing would record what it invites.
        """
        capture = self._audio_capture
        if capture is None:
            return
        if not capture.is_delivering_audio:
            self._speak_now_pending = detail
            return
        self._speak_now_pending = None
        self._set_listening_overlay(detail)

    @QtCore.Slot()
    def _on_capture_audio_started(self) -> None:
        """A recording's first block arrived: paint its held invitation.

        A delayed writer, so it re-checks: a capture still running whose own
        block it was (a stale signal of a stopped capture finds the next one
        still silent, or `_audio_capture` None), and no live text a streaming
        session has painted meanwhile.
        """
        detail = self._speak_now_pending
        capture = self._audio_capture
        if detail is None or capture is None or not capture.is_delivering_audio:
            return
        self._speak_now_pending = None
        if self._streaming_recording and (
            self._stream_text_state.live_text
            or self._stream_text_state.last_partial_text
        ):
            return
        with self._overlay_batch():
            self._set_listening_overlay(detail)

    def _start_batch_recording(
        self,
        settings_snapshot: AppSettings,
        *,
        waiting_for_model: bool = False,
        preload_phase_word: str = "loading",
    ) -> None:
        try:
            capture = self._build_audio_capture()
        except Exception as exc:
            # The caller has already shown "Listening". Without this the
            # exception escapes the Qt slot, PySide6 prints a traceback and
            # continues, and the overlay stays on "Starting dictation. Please
            # wait..." forever with no error and no way to tell what happened
            # -- every retry reproducing it. The streaming path guards the
            # same call for the same reason.
            self._logger.exception("Failed to open the microphone")
            self._overlay.set_state("Error", f"Failed to start recording: {exc}")
            return
        self._active_batch_settings = _settings_with_displayed_local_language(
            settings_snapshot
        )
        self._active_session_mode = "batch"
        self._streaming_recording = False
        self._stream_text_state.reset()

        # Play beep BEFORE starting capture so the microphone does not
        # pick up the beep sound (winsound.Beep is synchronous/blocking).
        beep_started_at = time.perf_counter()
        self._play_start_beep()
        beep_ms = round((time.perf_counter() - beep_started_at) * 1000)

        capture_started_at = time.perf_counter()
        try:
            capture.start()
        except AudioCaptureError as exc:
            self._active_batch_settings = None
            self._overlay.set_state("Error", str(exc))
            self._logger.exception("Audio capture failed to start")
            self._repair_audio_system_if_needed(exc)
            return
        self._log_recording_start_timing("batch", beep_ms, capture_started_at, capture)

        self._audio_capture = capture
        self._arm_audio_callback_watchdog(capture)
        self._invite_speech(
            " ".join(
                part
                for part in (
                    (
                        f"Selected model '{settings_snapshot.model_size}' is still "
                        f"{preload_phase_word}. You can record now; transcription "
                        "will wait for it."
                        if waiting_for_model
                        else ""
                    ),
                    "Speak now. Press hotkey again to stop.",
                )
                if part
            )
        )

    def _begin_stream_connect(self, transcriber) -> None:
        """Start the provider's stream without blocking the Qt thread.

        A remote provider's `start_stream` performs a network handshake:
        Deepgram waits up to 8 s for its socket and the AssemblyAI SDK connects
        synchronously. Called inline that froze the whole UI -- overlay, tray
        and settings -- for the entire handshake, right at the moment the user
        pressed the hotkey and expected to start talking.

        The microphone is therefore opened immediately and the handshake runs on
        a worker thread. Audio recorded in the meantime is buffered and handed
        over in order once the stream is ready, so nothing is lost; before this
        the same seconds were lost anyway, only with a frozen window on top.

        Local engines connect to nothing and return immediately, so they simply
        pass straight through this path.
        """
        self._stream_connect_generation += 1
        generation = self._stream_connect_generation
        # Identifies THIS handshake. Only a later handshake replaces it, so a
        # detached aborter can tell "my session is still the published one"
        # from "a newer session owns this transcriber" without depending on
        # counters the teardown path also touches, or on
        # `_active_stream_transcriber`, which is briefly None while the next
        # session is starting and is a shared cached object either way.
        connect_token = object()
        self._stream_connect_token = connect_token
        # The same object under a second name, because the two answer
        # different questions and therefore need different lifetimes.
        # `_stream_connect_token` answers "has a NEWER HANDSHAKE replaced
        # mine", which a detached aborter still has to be able to ask after
        # its session was torn down, so nothing but `_begin_stream_connect`
        # may write it. `_stream_session_token` answers "is the session that
        # produced this event still the live one", so every path that ends a
        # session clears it -- otherwise a cancelled session's token still
        # matched, and its provider's late `on_error` tore down whatever the
        # user had started since.
        self._stream_session_token = connect_token
        cancellation: StreamAudioCancellation | None = None
        set_audio_cancellation = getattr(
            transcriber, "set_stream_audio_cancellation", None
        )
        if callable(set_audio_cancellation):
            cancellation = StreamAudioCancellation()
            self._active_stream_audio_cancellation = cancellation
            set_audio_cancellation(cancellation)
        with self._stream_preconnect_lock:
            self._stream_preconnect_chunks = []
            self._stream_preconnect_dropped = False
            # A recorded failure lives until the finalize that joined its
            # handshake reads it; what no registered job can still read is
            # dropped here, at the one place a handshake begins.
            still_awaited = {job.connect_generation for job in self._jobs.values()}
            self._stream_connect_failures = {
                recorded: cause
                for recorded, cause in self._stream_connect_failures.items()
                if recorded in still_awaited
            }

        def _on_runtime_error(error_text: str) -> None:
            # The token is captured, not read when the callback fires: a
            # provider whose session was cancelled still owns this closure and
            # must be answered with the identity of the session it was
            # registered for, never with whatever is live by then.
            with self._stream_preconnect_lock:
                if not self._stream_audio_retired(generation) and (
                    cancellation is None or not cancellation.requested()
                ):
                    # Stop owns errors through the provider's finalization.
                    # Keep the cause even after the buffered handoff: a
                    # queued finalize may be canceled before it can ask the
                    # provider, and the abort clears the provider's state.
                    self._stream_connect_failures.setdefault(
                        generation,
                        _StreamConnectFailure(error_text, from_runtime_callback=True),
                    )
            self._emit_stream_runtime_failure(connect_token, error_text)

        def _on_partial(text: str) -> None:
            with self._transcription_result_lock:
                if (
                    self._shutdown_started
                    or connect_token is not self._stream_session_token
                ):
                    return
                if text and text.strip():
                    self._published_stream_partial = (connect_token, text)
            self.transcription_partial.emit(connect_token, text)

        def _start_and_flush() -> None:
            try:
                transcriber.start_stream(
                    on_partial=_on_partial,
                    on_error=_on_runtime_error,
                )
            except BaseException as exc:
                self._retire_failed_stream_connect(generation)
                error_text = self._stream_connect_error_text(exc)
                # Recorded before the emit: a finalize worker joining this
                # thread reads it right after the join returns.
                self._record_stream_connect_failure(generation, error_text)
                self.stream_connect_finished.emit(generation, False, error_text)
                return
            # Flush here, on this thread, while still ordered ahead of any
            # further callback: `_on_stream_audio_chunk` keeps appending to the
            # buffer until it is cleared under the same lock.
            failure = self._flush_preconnect_buffer(
                generation, transcriber, cancellation
            )
            if failure is not None:
                failure = self._record_stream_connect_failure(
                    generation, failure, keep_earlier_report=True
                )
            self.stream_connect_finished.emit(
                generation, failure is None, failure or ""
            )

        done: concurrent.futures.Future[None] = concurrent.futures.Future()

        def _connect() -> None:
            try:
                _start_and_flush()
            finally:
                done.set_result(None)

        thread = threading.Thread(
            target=_connect,
            name="stt-stream-connect",
            daemon=True,
        )
        # Kept so the finalizer can wait for the handshake. Calling
        # `stop_stream()` while `start_stream()` is still running leaves the
        # provider's session half-published: the stop raises "not active", the
        # connect thread then publishes an ownerless socket and marks it
        # active, and every later dictation fails with "session already
        # active" for the rest of the app's life.
        self._stream_connect_thread = thread
        self._stream_connect_done = done
        thread.start()

    @staticmethod
    def _stream_connect_error_text(exc: BaseException) -> str:
        if isinstance(exc, NotImplementedError):
            return str(exc) or "Streaming is not supported by this engine."
        if isinstance(exc, TranscriptionError):
            return str(exc) or "Streaming failed to start."
        return f"Failed to start streaming: {exc}"

    def _flush_preconnect_buffer(
        self, generation: int, transcriber, cancellation: StreamAudioCancellation | None
    ) -> str | None:
        """Hand buffered audio to the now-ready stream. Returns an error text.

        Runs on the connect worker thread, never on the PortAudio callback, so
        it is allowed to wait -- and it has to. Deepgram's send queue holds 32
        chunks (3.2 s of audio) while this buffer may hold 62.5 s, and a bare
        loop of nonblocking pushes emptied it far too fast for the provider's
        sender thread to be scheduled at all: measured, 33 pushes complete in
        about 45 us against CPython's 5 ms switch interval, so chunk 33 was
        rejected and the dictation failed on a socket that had just connected.
        Each push therefore carries
        `STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S` as a wait budget, which a
        provider with no bounded queue simply ignores.

        The generation is re-checked between chunks: waiting means the flush
        can now outlive the session that started it, and a retired or
        cancelled session must stop pushing rather than spend a budget per
        remaining chunk on audio nobody wants.
        """
        while True:
            with self._stream_preconnect_lock:
                if self._stream_audio_retired(generation):
                    # A newer session owns the buffer now. Refusing to push is
                    # not enough -- clearing it here destroyed the *live*
                    # session's buffer, after which its audio bypassed
                    # buffering and was pushed into a transcriber that was
                    # still connecting, killing the brand-new dictation.
                    return None
                pending = self._stream_preconnect_chunks
                if pending is None:
                    return None
                if not pending:
                    # Empty and still current: clear the flag under the lock so
                    # the next callback pushes directly and cannot overtake us.
                    self._stream_preconnect_chunks = None
                    dropped = self._stream_preconnect_dropped
                    break
                self._stream_preconnect_chunks = []
            for chunk in pending:
                with self._stream_preconnect_lock:
                    if self._stream_preconnect_chunks is None:
                        return None
                if self._stream_audio_retired(generation):
                    return None
                try:
                    transcriber.push_audio_chunk(
                        chunk,
                        block_timeout_s=STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S,
                    )
                except Exception as exc:
                    # Cancel or Quit can stop the sender while this push is
                    # waiting for a queue slot. Its timeout then belongs to
                    # the interrupted handoff, not to a new provider failure.
                    if isinstance(exc.__cause__, Full) and (
                        self._stream_audio_retired(generation)
                        or (cancellation is not None and cancellation.requested())
                    ):
                        return None
                    self._logger.exception("Failed to flush buffered stream audio")
                    return f"Streaming chunk push failed: {exc}"
        if dropped:
            self._logger.warning(
                "streaming_preconnect_buffer_overflow: the speech service "
                "could not take buffered audio fast enough."
            )
        return None

    def _retire_failed_stream_connect(self, generation: int) -> None:
        """Silence the audio callback and drop the buffer of ONE handshake.

        Both writes belong to the handshake whose `start_stream` raised, so
        both are guarded by its generation and made under one hold of the
        lock. `_stream_chunk_error_reported` used to be written with no
        generation check at all, while the buffer drop beside it and the
        completion signal's handler both had one: a session the user had
        already cancelled therefore set the flag for the session that replaced
        it, and since only `_start_streaming_recording` ever clears the flag,
        that session dropped every audio chunk from then on and still
        delivered its one recorded chunk as a successful "Done".

        The flag comes first for the same reason it always did: otherwise the
        callback falls through to `push_audio_chunk` on a transcriber whose
        `start_stream` just raised, and "Streaming chunk push failed: session
        is not active" reaches the user instead of the real cause, such as an
        invalid API key.
        """
        with self._stream_preconnect_lock:
            if generation != self._stream_connect_generation:
                return
            self._stream_chunk_error_reported = True
            self._stream_preconnect_chunks = None

    def _record_stream_connect_failure(
        self, generation: int, error_text: str, *, keep_earlier_report: bool = False
    ) -> str:
        """Keep a failed handshake's cause for the finalize that joins it.

        Under the handshake's own generation, and not gated on the live one:
        a cancel during the pending finalize runs `_reset_streaming_state`,
        which bumps the generation, while the worker is still parked in its
        join -- gated, a failure arriving after the cancel was refused, and
        the reset cleared one recorded before it, so the worker found
        nothing either way, called `stop_stream()` on a session never
        published and reported "Streaming session is not active" for a
        handshake that had failed on an invalid key (the wave-12
        concurrency lens). The record is the joining finalize's to consume.
        An already reported runtime cause is more specific than a flush failure.
        """
        with self._stream_preconnect_lock:
            earlier = self._stream_connect_failures.get(generation)
            if keep_earlier_report and earlier is not None:
                error_text = earlier.text
            self._stream_connect_failures[generation] = _StreamConnectFailure(
                error_text
            )
        return error_text

    def _stream_connect_failure_for(
        self, job: _TranscriptionJob | None
    ) -> _StreamConnectFailure | None:
        """Read the stream failure until its finalizer and recovery are done."""
        if job is None or job.mode != "streaming":
            return None
        with self._stream_preconnect_lock:
            return self._stream_connect_failures.get(job.connect_generation)

    def _stream_failure_on_cancel(self, job: _TranscriptionJob | None) -> str | None:
        failure = self._stream_connect_failure_for(job)
        if failure is not None:
            return failure.text
        cancellation = job.stream_audio_cancellation if job is not None else None
        if cancellation is not None:
            if cancellation.provider_failed_before_cancel():
                # The provider records its failure before notifying the controller.
                return "The speech service failed before the stream was canceled."
            if cancellation.socket_write_failed():
                return _STREAM_WRITE_FAILURE_MESSAGE
        return None

    def _on_stream_connect_finished(
        self, generation: int, ok: bool, error_text: str
    ) -> None:
        if generation != self._stream_connect_generation:
            return  # a newer session replaced this one while it connected
        if not ok:
            if self._stream_finalize_pending:
                # The dictation has been stopped, and its finalize worker
                # joins this very handshake before it does anything else,
                # so it finds the failure recorded and reports it -- once,
                # with the cause. Reporting it here as well tore the
                # session down under that worker, whose own `stop_stream()`
                # on a provider that never started then arrived as a second
                # report: "Streaming session is not active" painted over
                # the invalid key, and a second failure mark on the
                # recording.
                self._logger.debug(
                    "stream_connect_failed_after_stop: the finalize reports it"
                )
                return
            # The generation check above already established that this is the
            # live session, so the live session token is this handshake's own.
            self._on_stream_runtime_failed(
                self._stream_session_token,
                error_text or "Streaming failed to start.",
            )
            return
        if not self._streaming_recording or self._stream_abort_requested:
            return
        if self._stream_finalize_pending:
            # The dictation has been stopped and its finalize is in flight;
            # the handshake only landed late enough for its buffered audio to
            # be handed over. `_streaming_recording` is still True until the
            # result is delivered, so without this the line below would
            # replace "Finalizing streaming transcript..." with an invitation
            # to speak into a session the user has already ended.
            return
        if not (
            self._stream_text_state.live_text
            or self._stream_text_state.last_partial_text
        ):
            self._invite_speech(
                "Streaming active. Speak now, press hotkey to finalize."
            )

    def _start_streaming_recording(self) -> None:
        settings_snapshot = replace(self._settings)
        runtime_lease: _TranscriberRuntimeLease | None = None
        try:
            # Cleared before the handshake starts, not after. The connect
            # thread sets this flag when `start_stream` fails, and it wins
            # the race against a later reset from this thread every time
            # (measured 200/200), so resetting afterwards silently undid the
            # very protection it exists for.
            self._stream_chunk_error_reported = False
            runtime_lease = self._acquire_transcriber_runtime(settings_snapshot)
            transcriber = runtime_lease.transcriber
            self._begin_stream_connect(transcriber)
        except NotImplementedError as exc:
            if runtime_lease is not None:
                self._abandon_leased_stream(runtime_lease)
            self._overlay.set_state("Error", str(exc))
            return
        except TranscriptionError as exc:
            if runtime_lease is not None:
                self._abandon_leased_stream(runtime_lease)
            self._overlay.set_state(
                "Error", self._transcription_error_text(settings_snapshot, exc)
            )
            return
        except Exception as exc:
            if runtime_lease is not None:
                self._abandon_leased_stream(runtime_lease)
            self._logger.exception("Failed to start streaming transcriber")
            self._overlay.set_state("Error", f"Failed to start streaming: {exc}")
            return
        except BaseException:
            if runtime_lease is not None:
                self._abandon_leased_stream(runtime_lease)
            raise

        try:
            capture = self._build_audio_capture(
                chunk_callback=self._on_stream_audio_chunk
            )
        except Exception as exc:
            self._abandon_leased_stream(runtime_lease)
            self._logger.exception("Failed to open the microphone for streaming")
            self._overlay.set_state("Error", f"Failed to start recording: {exc}")
            return

        # Publish the session before starting PortAudio. A stream is allowed to
        # deliver its first callback from inside ``start()``; publishing these
        # references afterward silently dropped those first audio blocks.
        self._stream_abort_requested = False
        self._stream_insertion_suspended = False
        self._stream_insert_held = False
        self._stream_insert_failures = 0
        self._stream_text_state.reset()
        self._active_session_mode = "streaming"
        self._streaming_recording = True
        self._active_stream_transcriber = transcriber
        self._active_stream_runtime_lease = runtime_lease
        self._active_stream_settings = settings_snapshot
        self._audio_capture = capture

        # Play beep BEFORE starting capture so the microphone does not
        # pick up the beep sound (winsound.Beep is synchronous/blocking).
        beep_started_at = time.perf_counter()
        self._play_start_beep()
        beep_ms = round((time.perf_counter() - beep_started_at) * 1000)

        capture_started_at = time.perf_counter()
        try:
            capture.start()
        except AudioCaptureError as exc:
            self._audio_capture = None
            self._active_stream_transcriber = None
            self._active_stream_runtime_lease = None
            self._active_stream_settings = None
            self._abandon_leased_stream(runtime_lease)
            self._reset_streaming_state()
            self._overlay.set_state("Error", str(exc))
            self._logger.exception("Audio capture failed to start")
            self._repair_audio_system_if_needed(exc)
            return

        self._log_recording_start_timing(
            "streaming", beep_ms, capture_started_at, capture
        )
        self._active_batch_settings = None
        self._arm_audio_callback_watchdog(capture)
        # Always armed. The poll itself decides what a focus change means
        # (abort, or suspend insertion); gating the timer on the abort flag
        # left the suspension unreachable and dropped the protection
        # entirely -- live partials then pasted into whatever window
        # happened to be in front.
        self._focus_poll_timer.start()
        if not (
            self._stream_text_state.live_text
            or self._stream_text_state.last_partial_text
        ):
            with self._stream_preconnect_lock:
                still_connecting = self._stream_preconnect_chunks is not None
            self._invite_speech(
                # Honest about the handshake, and explicit that speaking now is
                # safe -- the audio is being buffered, not thrown away.
                "Connecting to the speech service. You can speak now."
                if still_connecting
                else "Streaming active. Speak now, press hotkey to finalize."
            )

    def _abandon_leased_stream(self, runtime_lease: _TranscriberRuntimeLease) -> None:
        transferred = False
        try:
            transferred = self._teardown_pending_stream_connect(
                runtime_lease.transcriber, runtime_lease=runtime_lease
            )
        except BaseException:
            self._logger.exception("Failed to tear down a pending stream connect")
        finally:
            if not transferred:
                runtime_lease.release()

    def _teardown_pending_stream_connect(
        self, transcriber, *, runtime_lease: _TranscriberRuntimeLease | None = None
    ) -> bool:
        """Retire the stream and take responsibility for releasing its lease.

        An overlapping dictation gets an isolated runtime while this provider
        finishes its own handshake, buffered audio push or native worker.
        """
        self._cancel_active_stream_audio()
        self._active_stream_audio_cancellation = None
        thread = self._stream_connect_thread
        done = self._stream_connect_done
        self._stream_connect_thread = None
        self._stream_connect_done = None
        self._stream_connect_generation += 1
        # Abandoning the handshake abandons the session, so its identity stops
        # matching here too. `_stream_connect_token` is deliberately NOT
        # cleared: the detached aborter below reads it to tell a newer
        # handshake from its own.
        self._retire_published_stream_partial()
        with self._stream_preconnect_lock:
            self._stream_preconnect_chunks = None

        if runtime_lease is not None:
            # If Thread.start failed there is no worker to resolve the Future.
            connect_done = done if thread is not None and thread.is_alive() else None
            self._abort_stream_runtime(
                transcriber, runtime_lease, connect_done=connect_done
            )
            return True

        # Without a lease, a newer handshake may have reused this provider
        # before the aborter wakes.
        token = self._stream_connect_token

        def _abort() -> None:
            if token is not None and self._stream_connect_token is not token:
                self._logger.info(
                    "Skipping a stale stream abort: a newer session owns "
                    "this transcriber now."
                )
                return
            self._abort_stream_for_cleanup(transcriber)

        def _wait_then_abort() -> None:
            thread.join(timeout=STREAMING_CONNECT_JOIN_TIMEOUT_S)
            _abort()

        try:
            if thread is None or not thread.is_alive():
                _abort()
                return False
            threading.Thread(
                target=_wait_then_abort, name="stt-stream-connect-abort", daemon=True
            ).start()
        except BaseException:
            self._logger.exception("Failed to tear down a pending stream connect")
        return False

    @staticmethod
    def _audio_capture_runtime_context(capture: AudioCapture) -> tuple[bool, int]:
        """Snapshot diagnostics before ``capture.stop()`` mutates its state."""
        try:
            warm_value = capture.uses_warm_stream
        except (AttributeError, RuntimeError):
            warm_value = getattr(capture, "_warm_attached", False)
        try:
            callback_count = max(0, int(getattr(capture, "callback_count", 0)))
        except (TypeError, ValueError, RuntimeError):
            callback_count = 0
        return bool(warm_value), callback_count

    def _log_recording_start_timing(
        self,
        mode: str,
        beep_ms: int,
        capture_started_at: float,
        capture: AudioCapture,
    ) -> None:
        """Diagnose slow recording starts (audio is lost until capture runs).

        On locked-down machines opening the microphone can take seconds; this
        makes the culprit visible in the log so 'my first words are cut off'
        reports can be verified and the keep_microphone_warm option suggested.

        A warm stream opens nothing, yet drops every block until the capture
        attaches, so the Qt thread's own delay counts too: from the record
        hotkey's `MSG.time` to the start of its handling
        (`press_to_handle_ms`, the press waiting behind other work) and to
        this moment, the capture running (`press_to_capture_ms`). Owner
        report 2026-10-23: first words missing from the WAV with the warm
        stream on, on a laptop at 100% CPU; the log had no figure for that
        span. `n/a` for a start not made with the hotkey.
        """
        capture_ms = round((time.perf_counter() - capture_started_at) * 1000)
        warm, _callback_count = self._audio_capture_runtime_context(capture)
        press_to_handle_ms = self._ms_since_start_press(self._start_handled_ms)
        press_to_capture_ms = self._ms_since_start_press(message_clock_ms())
        late_capture = (
            press_to_capture_ms is not None
            and press_to_capture_ms >= RECORDING_START_SLOW_MS
        )
        level = (
            logging.WARNING
            if capture_ms >= RECORDING_START_SLOW_MS or late_capture
            else logging.INFO
        )
        notes = []
        if capture_ms >= RECORDING_START_SLOW_MS and not warm:
            notes.append(
                "slow microphone open; speech before this point is lost — "
                "consider enabling keep_microphone_warm"
            )
        if late_capture:
            notes.append(
                "speech between the hotkey press and this point was not recorded"
            )
        self._logger.log(
            level,
            "recording_start_timing mode=%s press_to_handle_ms=%s "
            "press_to_capture_ms=%s beep_ms=%d capture_start_ms=%d "
            "warm_stream=%s%s",
            mode,
            "n/a" if press_to_handle_ms is None else press_to_handle_ms,
            "n/a" if press_to_capture_ms is None else press_to_capture_ms,
            beep_ms,
            capture_ms,
            warm,
            f" ({'; '.join(notes)})" if notes else "",
        )

    def _ms_since_start_press(self, now_ms: int | None) -> int | None:
        """Milliseconds from the record hotkey press that started this
        recording to `now_ms` on the message clock; None without a press, off
        Windows, or for a mark before the press."""
        press = self._start_press_ms
        if press is None or now_ms is None:
            return None
        if not message_time_not_after(press, now_ms):
            return None
        return (now_ms - press) % TICK_COUNT_MODULUS

    def _arm_audio_callback_watchdog(self, capture: AudioCapture) -> None:
        self._arm_capture_health(capture)
        self._audio_callback_watchdog_capture = capture
        self._audio_callback_watchdog_extended = False
        self._audio_callback_watchdog_timer.start(
            AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS
        )

    def _cancel_audio_callback_watchdog(
        self,
        capture: AudioCapture | None = None,
    ) -> None:
        if capture is None or self._capture_health_capture is capture:
            self._disarm_capture_health()
        if capture is not None and self._audio_callback_watchdog_capture is not capture:
            return
        self._audio_callback_watchdog_timer.stop()
        self._audio_callback_watchdog_capture = None

    def _on_audio_callback_watchdog_timeout(self) -> None:
        """No first block yet: wait for a starved stream, abort a dead one.

        Two stages. At `AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS` a stream
        that PortAudio still reports active is starved rather than dead -- on
        a machine at 100% CPU the callback thread is simply not scheduled,
        and the device keeps capturing into the `AUDIO_INPUT_BUFFER_S` buffer
        meanwhile -- so the stall is logged and the watchdog re-armed up to
        `AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS`. Aborting there, as
        this did at 2 s, threw away a recording whose audio was on its way:
        the field report "a recording stops on its own right away and a red
        error appears". A stream PortAudio reports stopped is aborted at
        once, and so is anything still silent at the hard limit. An overlay
        that has not invited speech yet (`_invite_speech`) stays "Starting"
        and says the microphone has sent nothing; one that said "Speak now"
        (a warm stream delivering at the attach, stalled since) keeps it,
        since that stream's audio waits in the buffer.
        """
        capture = self._audio_callback_watchdog_capture
        self._audio_callback_watchdog_capture = None
        if (
            self._shutdown_started
            or capture is None
            or capture is not self._audio_capture
        ):
            return

        warm_stream, callback_count = self._audio_capture_runtime_context(capture)
        try:
            has_received_audio = bool(capture.has_received_audio)
        except (AttributeError, RuntimeError):
            has_received_audio = callback_count > 0
        if has_received_audio:
            return

        try:
            stream_active = capture.stream_is_active()
        except (AttributeError, RuntimeError):
            stream_active = None
        if not self._audio_callback_watchdog_extended and stream_active is not False:
            self._audio_callback_watchdog_extended = True
            self._audio_callback_watchdog_capture = capture
            self._logger.warning(
                "audio_capture_callback_slow mode=%s waited_ms=%d warm_stream=%s "
                "stream_active=%s; waiting up to %d ms for the first block (a "
                "starved callback thread delivers late, its audio is buffered)",
                self._active_session_mode,
                AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS,
                warm_stream,
                stream_active,
                AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS,
            )
            self._audio_callback_watchdog_timer.start(
                AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS
                - AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS
            )
            if self._speak_now_pending is not None:
                # Still "Starting": say what it waits for. The owner asked
                # whether the app was recording at all (2026-10-23).
                with self._overlay_batch():
                    self._set_listening_overlay(
                        "No audio from the microphone yet. Wait for 'Speak now'.",
                        starting=True,
                    )
            return

        self._logger.error(
            "audio_capture_callback_timeout mode=%s timeout_ms=%d "
            "warm_stream=%s callback_count=%d stream_active=%s",
            self._active_session_mode,
            (
                AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS
                if self._audio_callback_watchdog_extended
                else AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS
            ),
            warm_stream,
            callback_count,
            stream_active,
        )
        detail = "Microphone capture started but did not deliver audio. Please retry."
        if warm_stream:
            # A dead warm stream (its device was switched or removed) would
            # otherwise fail every following recording too; restart it on the
            # freshly enumerated device list so the next attempt works.
            detail = (
                "Microphone capture started but did not deliver audio. "
                "Restarting the warm microphone stream - please retry. "
                "Disable Keep microphone warm if it repeats."
            )
        if self._streaming_recording:
            # A callback can fill the buffer after the check above. The
            # streaming failure path keeps those bytes for Retry and retires
            # the session without finalizing it.
            self._on_transcription_failed(detail)
            if warm_stream:
                self.request_audio_device_refresh()
            return

        # This is an abort, not a normal stop. A first callback can race with
        # the timeout after the check above; routing through ``stop_recording``
        # would then submit those late bytes for transcription and show an Error
        # at the same time. Preserve any late bytes for Retry, but never submit
        # them automatically from the timeout path.
        capture, wav_bytes = self._stop_active_capture()
        if wav_bytes:
            # Late bytes replace the slot; none leave the older failure it
            # holds retryable, as the dying stream's road does. Written
            # unconditionally, a timeout with no late bytes emptied that
            # failure's only copy.
            persisted, _ = self._persist_and_archive_recording(
                capture, wav_bytes, self._open_recording_language()
            )
            self._hold_failed_audio_for_retry(
                wav_bytes, self._last_persisted_recording_id if persisted else ""
            )
            if persisted:
                try:
                    self._last_recording_store.mark_failed(
                        detail,
                        expected_recording_id=self._last_persisted_recording_id or None,
                    )
                except Exception:
                    self._logger.exception("Failed to mark stalled recording")
        self._reset_streaming_state()
        self._overlay.set_state(
            "Error",
            detail,
            # Retry transcribes the slot: the late bytes when there were any,
            # an older failure otherwise, under an Error about this recording.
            error_action=None if wav_bytes else OVERLAY_ERROR_ACTION_NONE,
        )
        self._reveal_overlay_result(is_error=True)
        self._flush_deferred_background_results()
        if warm_stream:
            self.request_audio_device_refresh()
        else:
            self._recording_released_microphone()

    def _arm_capture_health(self, capture: AudioCapture) -> None:
        now = _health_clock()
        self._capture_health_capture = capture
        self._capture_health_last_tick_at = now
        self._capture_health_counted_from = now
        self._capture_warning = None
        self._capture_health_timer.start()

    def _disarm_capture_health(self) -> None:
        self._capture_health_timer.stop()
        self._capture_health_capture = None
        self._capture_warning = None

    def _on_capture_health_tick(self) -> None:
        """A running recording's microphone: still delivering, and signal?

        The first-callback watchdog covers the start; this covers the rest
        of the recording, for every engine and both modes. Two conditions:

        - **No block for a while** (a device unplugged, a driver stalled, a
          stream that died): past `AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS`
          the overlay shows the "No signal" warning, and a stream PortAudio
          reports stopped ends the recording at once; past
          `AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS` any stream does.
          A starved callback thread delivers late, not never, and its audio
          waits in the 20 s buffer, so a burst before the hard limit clears
          the warning and loses nothing. The recording ends through the
          normal stop (`_end_stalled_recording`), so what was captured is
          transcribed and delivered like any other recording.
        - **Digital silence** (`CaptureHealth.no_signal_s`: consecutive
          blocks below `AUDIO_NO_SIGNAL_LEVEL`) for `AUDIO_NO_SIGNAL_HINT_S`
          from the start, or for `AUDIO_NO_SIGNAL_AFTER_SOUND_S` once sound
          had been seen -- a muted or dead endpoint, or a noise gate in a
          pause. The line says only that no sound arrives; the recording
          runs on, and the line clears once a block carries signal (the live
          text comes back in streaming).

        The stall clock restarts at a tick that came
        `AUDIO_CAPTURE_HEALTH_SUSPEND_S` late (system sleep, a held Qt
        thread), so time the process did not run never counts as a stall.
        Reads one snapshot under the capture's lock; never waits.
        """
        capture = self._capture_health_capture
        if (
            capture is None
            or capture is not self._audio_capture
            or self._shutdown_started
        ):
            self._disarm_capture_health()
            return
        if self._recording_stop_in_progress:
            return
        now = _health_clock()
        late_s = now - self._capture_health_last_tick_at
        self._capture_health_last_tick_at = now
        if late_s > AUDIO_CAPTURE_HEALTH_SUSPEND_S:
            self._capture_health_counted_from = now
            self._logger.info(
                "audio_capture_health_resumed tick_late_s=%.1f: the app did not "
                "run (system sleep or a busy UI); the stall clock restarts",
                late_s,
            )
        try:
            health = capture.health()
        except Exception:
            self._logger.exception("Failed to read the capture's health")
            self._disarm_capture_health()
            return
        stalled_s = (
            None
            if health.silent_s is None
            else min(health.silent_s, now - self._capture_health_counted_from)
        )
        if stalled_s is not None and stalled_s * 1000 >= (
            AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS
        ):
            try:
                stream_active = capture.stream_is_active()
            except (AttributeError, RuntimeError):
                stream_active = None
            if (
                stalled_s * 1000 >= AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS
                or stream_active is False
            ):
                self._end_stalled_recording(capture, stalled_s, stream_active)
                return
            self._show_capture_warning(
                "stall",
                "The microphone stopped sending audio. If it does not resume "
                f"within {AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS // 1000} s, "
                "the recording ends and what was recorded is transcribed.",
                stalled_s=stalled_s,
                stream_active=stream_active,
            )
            return
        no_signal_limit_s = (
            AUDIO_NO_SIGNAL_AFTER_SOUND_S
            if health.signal_seen
            else AUDIO_NO_SIGNAL_HINT_S
        )
        if health.no_signal_s >= no_signal_limit_s:
            self._show_capture_warning(
                "no_signal",
                _NO_SOUND_LIVE_TEXT,
                no_signal_s=health.no_signal_s,
                after_sound=health.signal_seen,
            )
            return
        if self._capture_warning is not None:
            self._logger.info(
                "audio_capture_warning_cleared kind=%s", self._capture_warning
            )
            self._capture_warning = None
            live_text = (
                self._current_streaming_partial_text()
                if self._streaming_recording
                else ""
            )
            with self._overlay_batch():
                if live_text:
                    # What the live partials showed before the warning; the
                    # next partial carries on from it.
                    if len(live_text) > STREAMING_OVERLAY_MAX_CHARS:
                        live_text = (
                            f"...{live_text[-STREAMING_OVERLAY_MAX_CHARS:]}".strip()
                        )
                    self._overlay.set_state("Listening", f"Live: {live_text}")
                else:
                    self._set_listening_overlay(
                        "The microphone delivers audio again. Speak now."
                    )

    def _show_capture_warning(self, kind: str, detail: str, **figures) -> None:
        """Paint the recording's "No signal" warning; logged when it starts.

        Repainted on every tick while it holds: a streaming partial painted
        meanwhile would otherwise hide it for good. Identical paints move
        nothing."""
        if self._capture_warning != kind:
            self._capture_warning = kind
            self._logger.warning(
                "audio_capture_warning kind=%s mode=%s %s",
                kind,
                self._active_session_mode,
                " ".join(
                    f"{name}={value:.1f}"
                    if isinstance(value, float)
                    else f"{name}={value}"
                    for name, value in figures.items()
                ),
            )
        with self._overlay_batch():
            self._overlay.set_state(
                "Listening",
                detail,
                compact=True,
                warning=OVERLAY_WARNING_NO_SIGNAL,
            )
            self._overlay.ensure_compact_size()

    def _end_stalled_recording(
        self, capture: AudioCapture, stalled_s: float, stream_active: bool | None
    ) -> None:
        """The microphone stopped delivering mid-recording: end the recording
        through the normal stop, so the audio captured so far is persisted,
        archived, transcribed and delivered (or kept for Retry) like any
        other recording, and tell the tray, which outlasts the overlay's
        Processing and Done. No backlog wait: the stall outlasted the hard
        limit, or PortAudio says the stream stopped, so nothing is owed. A
        warm stream is restarted afterwards, as the first-callback watchdog
        does, so the next recording opens the device afresh."""
        warm_stream, callback_count = self._audio_capture_runtime_context(capture)
        self._logger.error(
            "audio_capture_stalled mode=%s stalled_s=%.1f stream_active=%s "
            "warm_stream=%s callback_count=%d: ending the recording and "
            "transcribing what was captured",
            self._active_session_mode,
            stalled_s,
            stream_active,
            warm_stream,
            callback_count,
        )
        self._disarm_capture_health()
        self.busy_overlay_error.emit(
            "The microphone stopped sending audio during the recording "
            "(disconnected or not responding), so the recording was ended. "
            "Transcription can only use the audio received before the interruption."
        )
        self.stop_recording(drain=False)
        if warm_stream:
            self.request_audio_device_refresh()

    def _build_audio_capture(self, chunk_callback=None) -> AudioCapture:
        vad = None
        if self._settings.vad_enabled:
            threshold = max(
                VAD_ENERGY_THRESHOLD_MIN,
                float(self._settings.vad_energy_threshold),
            )
            vad = EnergyVad(
                sample_rate=AUDIO_SAMPLE_RATE,
                energy_threshold=threshold,
                min_speech_ms=VAD_MIN_SPEECH_MS,
                max_silence_ms=VAD_MAX_SILENCE_MS,
            )
        input_device_name = str(getattr(self._settings, "input_device_name", "") or "")
        capture = AudioCapture(
            sample_rate=AUDIO_SAMPLE_RATE,
            channels=AUDIO_CHANNELS,
            vad=vad,
            auto_stop_callback=lambda: self.vad_auto_stop_requested.emit(capture),
            chunk_callback=chunk_callback,
            logger=self._logger,
            warm_stream=self._warm_mic_stream,
            device_key=input_device_name,
            # Resolved at stream open, never earlier: indices are only valid
            # until the next PortAudio re-enumeration.
            device_resolver=lambda name=input_device_name: (
                audio_devices.resolve_input_device(name)
            ),
            first_audio_callback=self.capture_audio_started.emit,
        )
        return capture

    def _sync_warm_microphone_stream(self) -> None:
        """Create, retarget, or tear down the shared warm stream per settings."""
        enabled = bool(getattr(self._settings, "keep_microphone_warm", False))
        if enabled and self._warm_mic_stream is None:
            self._warm_mic_stream = WarmMicrophoneStream(
                logger=self._logger,
                device_provider=self._warm_microphone_device,
                selected_key_provider=self._warm_microphone_selected_device,
            )
            self._start_warm_microphone_stream_async()
        elif not enabled and self._warm_mic_stream is not None:
            stream = self._warm_mic_stream
            self._warm_mic_stream = None
            # Deferred while a recording is attached (the global hotkey works
            # with the settings dialog open); an immediate close would
            # silently cut off that recording's audio source. Idle streams
            # close on a worker thread so a slow audio stack cannot block Qt.
            stream.request_close()
        elif enabled and self._warm_mic_stream is not None:
            stream = self._warm_mic_stream
            # One snapshot: three property reads are three lock acquisitions,
            # and an open can finish between them.
            opened, resolving, opening = stream.device_state()
            selected = self._warm_microphone_selected_device()
            if opened is None and not opening:
                # Not running (an earlier open failed); a settings save is a
                # natural retry point.
                self._start_warm_microphone_stream_async()
            elif opened is None:
                # An open is in flight. `ensure_started` no-ops on its
                # `_starting` guard, so the old "retry" branch let the open
                # finish on the previous device and nothing ever restarted
                # it -- the warm stream was then pinned to the old microphone
                # for the session, `attach` refused it, and every recording
                # cold-opened. But `opened_device_key` is None for the whole
                # of an open, so "opened != selected" restarted the open on
                # *every* save -- an opacity or hotkey change discarded it
                # and paid the cold-open latency twice. Only an open that is
                # opening a different microphone is restarted. The stream
                # publishes the key it read *before* resolving it, so this
                # sees the device the open will produce for the whole of the
                # device query -- published only afterwards, a save landing
                # inside that query saw None, asked for no restart, and the
                # open finished on the old microphone (measured: the setting
                # said mic-B, the stream opened mic-A, `attach` refused it
                # for the rest of the session).
                if resolving is not None and resolving != selected:
                    stream.request_restart()
            elif opened != selected:
                stream.request_restart()

    def _warm_microphone_selected_device(self) -> str:
        """The persisted microphone key the next warm-stream open will use."""
        return str(getattr(self._settings, "input_device_name", "") or "")

    def _warm_microphone_device(self) -> tuple[str, int | None]:
        """Resolve the currently selected microphone for a warm-stream open."""
        name = self._warm_microphone_selected_device()
        return name, audio_devices.resolve_input_device(name)

    def _start_warm_microphone_stream_async(self) -> None:
        """Open the warm stream off the UI thread; opening can take seconds
        on locked-down machines, which is exactly what this feature hides."""
        stream = self._warm_mic_stream
        if stream is None:
            return
        try:
            threading.Thread(
                target=stream.ensure_started,
                name="stt_app_warm_mic",
                daemon=True,
            ).start()
        except (RuntimeError, MemoryError) as exc:
            self._logger.warning(
                "Warm microphone worker could not start (%s). "
                "Recordings can still open the microphone on demand.",
                exc,
            )

    def _restart_warm_microphone_stream_after_resume(self) -> None:
        stream = self._warm_mic_stream
        if stream is None:
            return
        # request_restart defers while a recording is attached to the warm
        # stream and closes/reopens on a worker thread otherwise, so it cannot
        # yank the device from under an active or just-starting capture (the
        # old Qt-thread pre-check raced exactly that window).
        stream.request_restart()

    def _repair_audio_system_if_needed(self, exc: AudioCaptureError) -> None:
        """Re-enumerate when the failure was PortAudio not answering.

        That state is usually self-inflicted: a refresh whose ``sd._terminate``
        succeeded and whose ``sd._initialize`` failed leaves PortAudio down for
        the process lifetime, and every later recording fails identically.
        Re-enumerating initializes it again, so one failed recording becomes a
        hiccup instead of an app that stays deaf until it is restarted.
        """
        if not getattr(exc, "audio_system_unavailable", False):
            return
        self._logger.warning(
            "audio_system_unavailable_repair_requested mode=%s",
            self._active_session_mode,
        )
        self.request_audio_device_refresh()

    def request_audio_device_refresh(self) -> None:
        """Re-enumerate audio devices and restart the warm stream when idle.

        Public entry point for a manual refresh (settings dialog); device
        change notifications funnel into the same coalescing timer.
        """
        if not self._shutdown_started:
            self._audio_device_change_timer.start()

    def _start_audio_device_listener(self) -> None:
        if self._audio_device_listener is not None:
            return
        listener = AudioDeviceChangeListener(
            on_change=self._notify_audio_devices_changed,
            logger=self._logger,
        )
        if listener.start():
            self._audio_device_listener = listener
        else:
            self._logger.warning(
                "Audio device change notifications unavailable; microphone "
                "hot-plug and default-device switches need a manual refresh "
                "from Settings or an app restart."
            )

    def _notify_audio_devices_changed(self, kind: str) -> None:
        # This can run in the native listener. Invalidate before queuing the
        # Qt work so a capture already starting cannot attach to the old
        # default while a start tone or other Qt work delays the slot.
        warm = self._warm_mic_stream
        if kind == CHANGE_DEFAULT_DEVICE and warm is not None:
            warm.invalidate_default_device()
        self.audio_devices_changed.emit(kind)

    def _on_audio_devices_changed(self, kind: str) -> None:
        # Runs on the Qt thread via the queued signal connection. One physical
        # event raises several notifications (per role/endpoint), so coalesce
        # before reacting.
        if self._shutdown_started:
            return
        if kind == CHANGE_OUTPUT:
            # Never starts a refresh: that closes the idle warm microphone
            # for an output it never uses. A pending one is pushed back, as
            # every added/removed/state event did before outputs were told
            # apart, in case one burst changes both sides (assumed, not
            # measured: a Bluetooth headset switching profiles).
            if self._audio_device_change_timer.isActive():
                self._audio_device_change_timer.start()
            return
        self._logger.info("audio_device_change kind=%s", kind)
        self._audio_device_change_timer.start()

    def _capture_owns_the_microphone(self) -> bool:
        """A recording is starting, running or stopping."""
        return (
            self._audio_capture is not None
            or self._recording_start_in_progress
            or self._recording_stop_in_progress
        )

    def _on_audio_device_change_settled(self) -> None:
        if self._shutdown_started:
            return
        if self._capture_owns_the_microphone():
            # Never touch devices mid-recording; retried once the capture
            # stops via _maybe_resume_pending_audio_device_refresh.
            self._pending_audio_device_refresh = True
            return
        self._pending_audio_device_refresh = False
        try:
            threading.Thread(
                target=self._refresh_audio_devices_worker,
                name="stt_app_audio_device_refresh",
                daemon=True,
            ).start()
        except Exception as exc:
            # A starved interpreter cannot start another thread (`RuntimeError`,
            # or `MemoryError` when the stack cannot be allocated). Discharged
            # with no worker to run it, the refresh was simply gone -- a
            # hot-plugged or newly defaulted microphone stayed invisible
            # until the next device event -- and the exception escaped the
            # Qt slot. Owed again, it is retried at the next recording stop.
            self._pending_audio_device_refresh = True
            self._logger.warning(
                "Audio device refresh could not start its worker: %s", exc
            )

    def _refresh_audio_devices_worker(self) -> None:
        """Close the idle warm stream, re-enumerate PortAudio, reopen warm.

        Runs off the Qt thread because PortAudio calls can block for seconds
        on locked-down audio stacks. ``try_refresh_input_devices`` refuses to
        re-initialize while any stream is live, so a recording that slips in
        concurrently is never torn down; the refresh is retried later instead.
        """
        # One at a time. Several device notifications more than the settle
        # interval apart start one of these each; the PortAudio guard used
        # to serialize them, and it is deliberately not held across the
        # close any more (below), so they queue here instead of one closing
        # what the other has just reopened.
        with self._audio_device_refresh_lock:
            self._refresh_audio_devices_serialized()

    def _refresh_audio_devices_serialized(self) -> None:
        # The warm stream is closed *outside* the PortAudio guard. A cold
        # recording start takes that guard on the Qt thread, and a close on
        # a locked-down audio stack is bounded by nothing: held across it,
        # the guard froze the Qt thread for the whole close, after the start
        # beep had already played (measured: 3.0 s for a 3 s close, 30.0 s
        # for one that outlasted `_CLOSE_WAIT_S`, 0.000 s with the close
        # outside). Closing one stream while another opens is fine; only the
        # re-enumeration needs PortAudio to itself, and
        # `try_refresh_input_devices` holds the guard for exactly that, so a
        # warm open arriving during it waits and then opens on the fresh
        # list (`ensure_started` takes the guard before its gate).
        # This run discharges the refresh an earlier one left owed, because
        # it is about to perform it; its own refusals below arm the flag
        # again. Left armed, a refusal by the previous worker outlived this
        # one's success and the next recording stop closed, re-enumerated
        # and reopened the warm stream for a refresh that had already
        # happened. Cleared here and not at the end, so a device event
        # deferred on the Qt thread while this runs (a recording started
        # meanwhile) is not discharged by an enumeration that may predate
        # it.
        release_revision = self._microphone_release_revision
        self._pending_audio_device_refresh = False
        warm = self._warm_mic_stream
        if warm is not None and not warm.close_if_idle():
            self._defer_audio_device_refresh(release_revision)
            return
        refreshed = audio_devices.try_refresh_input_devices(self._logger)
        if not refreshed:
            # Something registered a stream between the close and the
            # re-enumeration -- the gap the guard hold used to cover. A warm
            # open (a settings save's retry landing in that gap; a restart
            # helper's reopen is refused by the generation bump) is closed
            # by one more round. A recording's stream is left alone and the
            # refresh deferred to its stop, as before: `close_if_idle`
            # refuses while one is attached, and a cold capture is not the
            # warm stream's to close. Not gated on `is_running`: a stream is
            # registered while `_stream` is already None in exactly the
            # states `close_if_idle` waits for -- a helper closing it, an
            # open in flight, a superseded open's retirement -- and the
            # gate skipped the round for those (measured: a save's reopen
            # handed to a restart helper, one refused round, the refresh
            # deferred to the next recording stop).
            warm = self._warm_mic_stream
            if warm is not None and warm.close_if_idle():
                refreshed = audio_devices.try_refresh_input_devices(self._logger)
        if not refreshed:
            self._defer_audio_device_refresh(release_revision)
        if self._shutdown_started:
            return
        warm = self._warm_mic_stream
        if warm is not None:
            warm.ensure_started()
        if refreshed and not self._shutdown_started:
            self.audio_devices_refreshed.emit()

    def _defer_audio_device_refresh(self, release_revision: int) -> None:
        self._pending_audio_device_refresh = True
        # The recording's stop normally resumes this. If it already did its
        # check, notify Qt instead. No recording end means no immediate retry,
        # so a persistent native failure cannot keep starting refresh workers.
        if release_revision != self._microphone_release_revision:
            self.audio_device_refresh_missed_recording_end.emit()

    def _resume_missed_audio_device_refresh(self) -> None:
        if not self._capture_owns_the_microphone():
            self._maybe_resume_pending_audio_device_refresh()

    def _recording_released_microphone(self) -> None:
        self._microphone_release_revision += 1
        self._maybe_resume_pending_audio_device_refresh()

    def _maybe_resume_pending_audio_device_refresh(self) -> None:
        if self._pending_audio_device_refresh and not self._shutdown_started:
            self._pending_audio_device_refresh = False
            self._audio_device_change_timer.start()

    def stop_recording(self, *, drain: bool = True) -> None:
        """End the recording and transcribe it.

        `drain` False skips the wait for a starved callback thread's backlog
        (`AudioCapture.stop`): the stall detector's stop, whose stream owes
        nothing any more."""
        if self._recording_stop_in_progress:
            return
        capture = self._audio_capture
        if capture is None:
            return

        self._recording_stop_in_progress = True
        waits = False
        try:
            # Bring the (possibly floating/hidden) overlay forward the moment the
            # hotkey stop is pressed, so the new state (Processing / Finalizing,
            # or an error) is visible immediately instead of only after the
            # transcript finishes. This reuses the same non-activating reveal as
            # recording start, so focus stays on the target window and the
            # pending insertion is unaffected.
            self._overlay.reveal_temporarily()
            self._cancel_audio_callback_watchdog(capture)
            # Keep forwarding accepted audio to the streaming provider from
            # this handoff through capture.stop(), including any backlog.
            self._stopping_capture = capture
            self._audio_capture = None
            warm_stream, callback_count = self._audio_capture_runtime_context(capture)
            # Review round 2 P2: the wait holds the Qt thread for seconds,
            # through which the overlay kept saying "Speak now". Painted
            # directly: `processEvents` would deliver queued signals (a
            # stream abort, a finished job) into the middle of this stop.
            waits = drain and capture.backlog_wait_expected()
            if waits:
                self._logger.info("audio_capture_stop_waits_for_backlog")
                self._overlay.set_state(
                    "Processing", "Collecting the microphone's delayed audio..."
                )
                self._overlay.paint_now()
            try:
                wav_bytes = capture.stop(drain=drain)
            except Exception as exc:
                self._logger.exception(
                    "Audio capture failed to stop mode=%s warm_stream=%s "
                    "callback_count=%d",
                    self._active_session_mode,
                    warm_stream,
                    callback_count,
                )
                self._active_batch_settings = None
                detail = f"Failed to stop microphone capture: {exc}"
                if self._streaming_recording:
                    self._abort_streaming_session(
                        detail,
                        beep=False,
                        finalize_stream=False,
                    )
                else:
                    self._overlay.set_state("Error", detail)
                return
            finally:
                self._stopping_capture = None
            # A callback can fail to forward audio while Stop waits for it.
            # Its Qt signal cannot run until this method returns. Finish the
            # failure here with the WAV we collected and retire that signal.
            stream_push_failure = self._stream_chunk_push_failure
            if stream_push_failure:
                self._on_transcription_failed(
                    stream_push_failure, stopped_audio=(capture, wav_bytes)
                )
                return
            language = self._open_recording_language()
            persisted = self._persist_last_recording_audio(wav_bytes, language)
            # The job's recording is the one this persist wrote, under the
            # id the write handed back. Registered from the store's slot, a
            # job whose write was refused -- a full disk, a locked file --
            # carried the previous recording's id: the finalize marked that
            # recording transcribing, and its retry's success completed,
            # with `save_last_wav` off deleted, a recording the user never
            # asked about (the wave-16 concurrency lens, on the real store).
            # "" says the store never received these bytes, and such a job
            # marks nothing. And the slot is not re-read for the id: a read
            # refused between the write and the registration -- a scanner
            # holding the freshly written state file -- answered "" while
            # the job kept marking, unkeyed, whatever the slot held when it
            # ended; demoted behind a newer recording, its completion
            # deleted that recording's audio and state (the wave-18 reach
            # lens, on the real store).
            source_recording_id = self._last_persisted_recording_id if persisted else ""
            if (
                wav_bytes
                and not self._streaming_recording
                and self._silence_gate_blocks(
                    capture,
                    wav_bytes,
                    recording_id=source_recording_id,
                    language=language,
                    interrupted=not drain,
                )
            ):
                self._active_batch_settings = None
                return
            source_audio_path = self._save_recording_artifacts(
                capture, wav_bytes, recording_id=source_recording_id
            )

            if self._streaming_recording:
                self._focus_poll_timer.stop()
                if self._stream_abort_requested:
                    self._abort_streaming_session(
                        "Streaming aborted.",
                        beep=False,
                        finalize_stream=False,
                    )
                    return
                if not wav_bytes and not self._current_streaming_partial_text().strip():
                    # The microphone delivered nothing by the stop -- a
                    # starved callback thread whose backlog did not come in
                    # time. Finalized, the empty stream ended as "No speech
                    # detected", a success that hid the loss of everything
                    # said; batch reports the same case as an error. (The
                    # capture records every block it streams, so no bytes
                    # means nothing was streamed; the partial check only
                    # keeps a stream that did show text on its own road.)
                    self._logger.error(
                        "audio_capture_empty mode=streaming warm_stream=%s "
                        "callback_count=%d",
                        warm_stream,
                        callback_count,
                    )
                    self._abort_streaming_session(
                        "No audio captured: the microphone delivered nothing "
                        "before the stop.",
                        beep=False,
                        finalize_stream=False,
                    )
                    return
                self._overlay.set_state(
                    "Processing", "Finalizing streaming transcript..."
                )
                self._submit_stream_finalize(
                    source_audio_path=source_audio_path,
                    wav_bytes=wav_bytes,
                    source_recording_id=source_recording_id,
                )
                return

            if not wav_bytes:
                self._logger.error(
                    "audio_capture_empty mode=%s warm_stream=%s callback_count=%d",
                    self._active_session_mode,
                    warm_stream,
                    callback_count,
                )
                self._overlay.set_state("Error", "No audio captured.")
                self._active_batch_settings = None
                return

            settings_snapshot = self._active_batch_settings or replace(self._settings)
            self._active_batch_settings = None
            if self._matching_model_preload_running(settings_snapshot):
                self._overlay.set_state(
                    "Processing",
                    f"Waiting for selected model '{settings_snapshot.model_size}' "
                    "to finish loading, then transcribing audio...",
                )
            else:
                self._overlay.set_state("Processing", "Transcribing audio...")
            self._submit_batch_transcription(
                wav_bytes,
                settings_snapshot,
                source_audio_path=source_audio_path,
                source_recording_id=source_recording_id,
            )
        finally:
            pending_toggles = self._pending_toggle_after_stop_count
            self._pending_toggle_after_stop_count = 0
            self._recording_stop_in_progress = False
            self._flush_deferred_background_results()
            self._recording_released_microphone()
            if waits:
                # Taken when the whole stop has returned, not when the wait
                # did: the persist, the artifacts, the silence scan and the
                # submit after it hold the Qt thread too (review round 3 F3).
                self._stop_wait_ended_ms = message_clock_ms()
            if pending_toggles % 2 == 1 and self._audio_capture is None:
                self._logger.info(
                    "Applying queued hotkey start after recording stop completed."
                )
                QtCore.QTimer.singleShot(0, self.start_recording)

    def _silence_gate_blocks(
        self,
        capture: AudioCapture,
        wav_bytes: bytes,
        *,
        recording_id: str,
        language: str,
        interrupted: bool,
    ) -> bool:
        """Skip transcription when the recording never rises above silence.

        Speech models hallucinate words from pure silence, so an opt-in gate
        checks the loudest 100 ms window of the recording against a
        user-tunable threshold (kept low so whispering still passes). The
        measured level is always logged so the threshold is easy to tune, and
        a gated recording with input signal remains selectable in the managed
        slot. Its session language travels with it when the slot rotates.
        A managed mark always names this recording's own ID.

        A recording loud enough for the level gate is also scored by the
        Silero speech model (`silero_vad`, thresholds and their measurements
        in `config.py`), because typing, a knock or room tone just above the
        gate are loud and are still not speech. It is skipped only when the
        gate is on and `SpeechCheck.no_speech` holds: a COMPLETE scan as
        recorded and a complete scan of the copy amplified by
        `SILERO_BATCH_QUIET_SPEECH_GAIN` both stayed below
        `SILERO_BATCH_MIN_PROBABILITY`. The second scan is what keeps quiet
        speech that a keystroke lifted over the level gate: Silero scores by
        level, and such speech scored as low as 0.025 as recorded. A scan the
        budget cut short, a measurement that failed and a graph that could not
        be loaded all leave the level gate's answer standing. The check runs
        only when its answer can skip -- the gate on and the level gate passed
        -- because it costs a scan on the Qt thread; every stop's
        `recording_peak_level` line says `silero_speech_seconds=not_run`
        otherwise, `loading` while the background load has not finished, and
        the measurement when it ran.
        """
        enabled = bool(getattr(self._settings, "silence_gate_enabled", False))
        try:
            peak_level = measure_peak_windowed_rms(wav_bytes)
        except Exception:
            self._logger.exception("Failed to measure recording peak level")
            return False
        if peak_level is None:
            # Unreadable audio is not silence: let it through so the failure
            # surfaces instead of the recording quietly disappearing.
            self._logger.warning(
                "recording_peak_level unmeasurable bytes=%d", len(wav_bytes or b"")
            )
            return False
        threshold = float(
            getattr(
                self._settings,
                "silence_gate_threshold",
                DEFAULT_SILENCE_GATE_THRESHOLD,
            )
        )
        speech: silero_vad.SpeechCheck | None = None
        speech_note = "not_run"
        if enabled and peak_level >= threshold:
            speech, speech_note = self._measure_speech_for_silence_gate(wav_bytes)
        self._logger.info(
            "recording_peak_level level=%.4f silence_gate_enabled=%s threshold=%.4f %s",
            peak_level,
            enabled,
            threshold,
            self._speech_measurement_log_fields(speech, speech_note),
        )
        if not enabled:
            return False
        if peak_level < AUDIO_NO_SIGNAL_LEVEL:
            # Not a quiet room: the microphone sent zeros (muted, or a dead
            # endpoint -- the owner's six such recordings followed an output
            # device change). Lowering the gate cannot help, so the text
            # names the device instead.
            reason = "no_signal"
            detail = (
                f"{_NO_SIGNAL_TEXT} Transcription skipped. Check that the "
                "microphone is connected, not muted, and selected in the "
                "overlay's microphone menu or Settings -> Audio, then record "
                "again."
            )
        elif peak_level < threshold:
            reason = "level"
            detail = (
                f"No speech detected (loudest 100 ms {peak_level:.4f}, gate "
                f"{threshold:.4f}). Transcription skipped. If this "
                "was speech, lower the silence gate in Settings -> Audio."
            )
        elif speech is not None and speech.no_speech:
            scored = max(
                speech.natural.max_probability,
                speech.amplified.max_probability if speech.amplified else 0.0,
            )
            reason = "speech_check"
            detail = (
                "No speech detected (the speech check scored it at most "
                f"{scored:.2f}, speech needs "
                f"{speech.min_probability:.2f}; loudest 100 ms "
                f"{peak_level:.4f}). Transcription skipped. If this "
                "was speech, switch the silence gate off in Settings -> Audio."
            )
        else:
            return False
        self._logger.info(
            "silence_gate_skipped reason=%s level=%.4f threshold=%.4f "
            "silero_max_probability=%s",
            reason,
            peak_level,
            threshold,
            # The level gate decides before the speech check is asked, so it
            # did not run (`not_run`), which is not a failed model.
            speech_note if speech is None else f"{speech.natural.max_probability:.3f}",
        )
        if interrupted and reason != "no_signal":
            error = "The microphone stopped sending audio during the recording."
            managed_id = recording_id
            recording_id = managed_id or uuid4().hex
            self._save_recording_artifacts(
                capture, wav_bytes, recording_id=recording_id
            )
            if managed_id:
                self._hold_failed_audio_for_retry(wav_bytes, managed_id)
                retry_detail = " Use Retry to transcribe the captured audio."
                try:
                    self._last_recording_store.mark_failed(
                        error, expected_recording_id=managed_id
                    )
                except Exception:
                    self._logger.exception("Failed to mark stalled recording")
            else:
                recorded_at = datetime.now()  # noqa: DTZ005 (local wall clock, as file names)
                retry_detail = self._recover_gated_audio_for_retry(
                    wav_bytes, recording_id, recorded_at, language
                )
            self._overlay.set_state(
                "Error",
                f"{error} Transcription skipped.{retry_detail}",
            )
            return True
        if reason == "no_signal":
            if recording_id:
                try:
                    self._last_recording_store.mark_completed(
                        expected_recording_id=recording_id
                    )
                except Exception:
                    self._logger.exception(
                        "Failed to release a recording with no signal"
                    )
        else:
            detail += self._retain_silence_gated_recording(
                wav_bytes, recording_id, language
            )
        self._overlay.set_state("Done", detail)
        return True

    def _retain_silence_gated_recording(
        self, wav_bytes: bytes, recording_id: str, language: str
    ) -> str:
        marked = None
        status_note = ""
        if recording_id:
            try:
                marked = self._last_recording_store.mark_skipped(
                    expected_recording_id=recording_id
                )
            except Exception:
                # The WAV reached the slot, but uncertain metadata must still
                # follow the store's existing recovery rules.
                self._logger.exception("Failed to mark silence-gated recording")
            if marked is None:
                status_note = " The recording's skip status could not be saved."
        last_recording_hint = (
            f" To transcribe the saved audio, open {_USE_LAST_RECORDING_PATH}."
        )
        if marked is not None and not self._settings.save_all_recordings:
            return last_recording_hint
        recording_id = recording_id or uuid4().hex
        recorded_at = datetime.now()  # noqa: DTZ005 (local wall clock, as file names)
        try:
            if marked is not None:
                recorded_at = self._managed_recording_time(marked.created_at)
            kept = self._keep_skipped_recording_copy(
                wav_bytes, recording_id, recorded_at, language
            )
        except OSError:
            self._logger.exception("Failed to keep silence-gated recording")
            if marked is not None:
                return " The archive copy could not be saved." + last_recording_hint
            return status_note + self._recover_gated_audio_for_retry(
                wav_bytes, recording_id, recorded_at, language
            )
        if marked is not None:
            configured = self._settings.recordings_dir
            if configured and kept.parent != Path(configured):
                return f" A local copy was saved to {kept}." + last_recording_hint
            return last_recording_hint
        return f"{status_note} The audio was saved to {kept}."

    def _recover_gated_audio_for_retry(
        self, wav_bytes: bytes, recording_id: str, recorded_at: datetime, language: str
    ) -> str:
        """Keep a gated capture without a verified managed or kept copy."""
        self._recorded_at_by_recording_id[recording_id] = recorded_at
        self._recorded_language_by_recording_id[recording_id] = language
        kept = self._write_unfinished_recording(
            wav_bytes, recording_id, recorded_at, language, verify_existing=True
        )
        self._hold_failed_audio_for_retry(wav_bytes, recording_id)
        retry = (
            "Use Retry transcription from the tray to transcribe the captured audio."
        )
        if kept is not None:
            self._secured_recordings[recording_id] = kept
            return f" The audio was saved for startup recovery. {retry}"
        detail = f"The audio could not be saved to disk and is held in memory. {retry}"
        self.busy_overlay_error.emit(detail)
        return f" {detail}"

    def _warm_up_speech_check(self) -> None:
        """Load the Silero session on a daemon thread while the gate is on.

        Building it imports ONNX Runtime and loads the graph -- 123-275 ms
        cold -- which must not happen inside a stop on the Qt thread. Called
        at start and on every settings reload; idempotent.
        """
        if bool(getattr(self._settings, "silence_gate_enabled", False)):
            silero_vad.start_loading()

    def _measure_speech_for_silence_gate(
        self, wav_bytes: bytes
    ) -> tuple[silero_vad.SpeechCheck | None, str]:
        """Silero's view of a stopped recording, and a log note when it has none.

        Bounded (`SILERO_BATCH_STOP_AFTER_SPEECH_S`, `SILERO_BATCH_MAX_SCAN_S`,
        both scans) because it runs on the Qt thread. A session not yet
        loaded is never built here: the stop answers "loading" -- unmeasured,
        which never skips -- and asks for the background load. Anything the
        scan raises is logged and read as unmeasured too.
        """
        if silero_vad.loaded_session() is None:
            silero_vad.start_loading()
            if silero_vad.load_failed_recently():
                return None, "unavailable"
            return None, "loading"
        try:
            checked = silero_vad.check_speech_wav(
                wav_bytes,
                min_probability=SILERO_BATCH_MIN_PROBABILITY,
                gain=SILERO_BATCH_QUIET_SPEECH_GAIN,
                stop_after_speech_s=SILERO_BATCH_STOP_AFTER_SPEECH_S,
                max_scan_s=SILERO_BATCH_MAX_SCAN_S,
            )
        except Exception:
            self._logger.exception("Failed to measure speech in the recording")
            return None, "unavailable"
        return checked, "" if checked is not None else "unavailable"

    @staticmethod
    def _speech_measurement_log_fields(
        speech: silero_vad.SpeechCheck | None, note: str = "unavailable"
    ) -> str:
        """The speech-check half of the `recording_peak_level` line.

        The fields describe the scan as recorded; `complete=False` marks one
        that stopped early -- on enough speech or on the budget -- so its
        speech seconds are a lower bound. `silero_amplified_max_probability`
        is `not_run` whenever the first scan settled the answer, and
        `unavailable` when the amplified scan was needed and failed. Without
        a measurement the line carries `note` instead: `not_run`, `loading`
        or `unavailable`.
        """
        if speech is None:
            return f"silero_speech_seconds={note}"
        natural = speech.natural
        if speech.amplified is not None:
            amplified = f"{speech.amplified.max_probability:.3f}"
        elif natural.complete and natural.max_probability < speech.min_probability:
            amplified = "unavailable"
        else:
            amplified = "not_run"
        return (
            f"silero_speech_seconds={natural.speech_seconds:.2f} "
            f"silero_max_probability={natural.max_probability:.3f} "
            f"silero_amplified_max_probability={amplified} "
            f"silero_scanned_s={natural.scanned_seconds:.1f}/"
            f"{natural.total_seconds:.1f} silero_complete={natural.complete}"
        )

    @QtCore.Slot(object)
    def _stop_capture_from_vad(self, capture: AudioCapture) -> None:
        """Voice-activity detection ended the recording on its own.

        Logged because it was not: a VAD stop looked exactly like a hotkey
        stop in the log, so a recording that ended by itself was
        indistinguishable from a bug. The user cannot tell either -- the
        overlay just moves on to Processing -- so the log is the only place
        this can be explained after the fact.
        """
        if capture is not self._audio_capture:
            return
        self._logger.info(
            "recording_auto_stopped_by_vad vad_enabled=%s energy_threshold=%s "
            "(no hotkey press; voice activity detection ended the recording)",
            getattr(self._settings, "vad_enabled", "n/a"),
            getattr(self._settings, "vad_energy_threshold", "n/a"),
        )
        self.stop_recording()

    def _play_start_beep(self) -> None:
        if not self._settings.start_beep_enabled:
            return
        tone = (
            (self._settings.start_beep_tone or DEFAULT_START_BEEP_TONE).strip().lower()
        )
        if tone not in VALID_START_BEEP_TONES:
            tone = DEFAULT_START_BEEP_TONE
        # Deliberately synchronous: the recording-start path plays the tone
        # before opening the capture so the microphone cannot record it.
        self._play_tone(tone)

    def _play_completion_beep(self) -> None:
        """Play the completion tone after a successful transcript insertion.

        Runs on a short-lived worker thread because winsound.Beep is
        synchronous: blocking the Qt thread for 50-150 ms after every insert
        would be pure latency. Unlike the start tone it is not timed around
        a capture; a paste with a target check plays it only when the
        verdict arrives, and skips it if a new recording started by then
        (`_recording_started_since`).
        """
        if not getattr(self._settings, "completion_beep_enabled", False):
            return
        tone = (
            str(
                getattr(
                    self._settings,
                    "completion_beep_tone",
                    DEFAULT_COMPLETION_BEEP_TONE,
                )
                or DEFAULT_COMPLETION_BEEP_TONE
            )
            .strip()
            .lower()
        )
        if tone not in VALID_START_BEEP_TONES:
            tone = DEFAULT_COMPLETION_BEEP_TONE
        try:
            threading.Thread(
                target=self._play_tone,
                args=(tone,),
                name="stt_app_completion_beep",
                daemon=True,
            ).start()
        except Exception as exc:
            # A starved interpreter cannot start another thread (`RuntimeError`,
            # or `MemoryError` when the stack cannot be allocated). The tone
            # is a courtesy after a paste that already landed; raised out
            # of the deferred flush's success arm, this reported the pasted
            # transcript as not inserted and armed Insert, which pasted it
            # a second time.
            self._logger.warning("Completion tone skipped: %s", exc)

    @staticmethod
    def _play_tone(tone: str) -> None:
        try:
            import winsound  # type: ignore
        except ImportError:
            winsound = None

        if winsound is None:
            try:
                QtGui.QGuiApplication.beep()
            except Exception:
                pass
            return

        try:
            if tone == "high":
                winsound.Beep(1300, 80)
                return
            if tone == "chime":
                winsound.Beep(880, 55)
                winsound.Beep(1170, 70)
                return
            if tone == "system":
                winsound.MessageBeep(winsound.MB_OK)
                return
            winsound.Beep(980, 70)
        except Exception:
            try:
                QtGui.QGuiApplication.beep()
            except Exception:
                pass

    def _resolve_recordings_dir(self) -> str:
        return str(resolve_recordings_dir(self._settings.recordings_dir))

    def _selectable_last_recording_path(self) -> Path | None:
        archived_dir = (
            self._resolve_recordings_dir()
            if self._settings.save_all_recordings
            else None
        )
        return self._last_recording_store.selectable_path(archived_dir)

    def _persist_last_recording_audio(
        self, wav_bytes: bytes, language_mode: str
    ) -> bool:
        """Store the recording as the managed last recording.

        `language_mode` is the selection the recording was made under: stored
        beside the audio (a Retry after a restart reads it) and remembered by
        the id the store hands back, which is how an in-memory Retry finds it.
        """
        self._last_persisted_recording_id = ""
        if not wav_bytes:
            return False
        # The slot is about to hold this recording: whatever it held, and
        # every other recording still waiting for its transcript, goes to a
        # durable file first.
        self._secure_recordings_without_transcript()
        try:
            self._keep_previous_managed_recording()
            state = self._last_recording_store.save_recording(
                wav_bytes,
                keep_after_success=self._settings.save_last_wav,
                language_mode=language_mode,
            )
            self._last_persisted_recording_id = str(
                getattr(state, "recording_id", "") or ""
            ).strip()
            if self._last_persisted_recording_id:
                self._recorded_language_by_recording_id[
                    self._last_persisted_recording_id
                ] = language_mode
            return True
        except Exception:
            self._logger.exception("Failed to persist last recording audio")
            return False

    def _keep_previous_managed_recording(self) -> None:
        """Protect recoverable audio the current process has no job for."""
        store = self._last_recording_store
        if not isinstance(store, LastRecordingStore):
            return
        state = store.load_for_edit()
        if state is None or state.recording_id in self._secured_recordings:
            return
        needs_copy = {"captured", "transcribing", "failed", SKIPPED_RECORDING_STATUS}
        if state.status == "canceled" and any(
            job.source_recording_id == state.recording_id
            and job.stashed_partial.strip()
            and not job.audio_copied
            for job in self._jobs.values()
        ):
            needs_copy.add("canceled")
        if state.status not in needs_copy:
            return
        # An empty expected ID confirms that a legacy WAV still has no ID.
        # The snapshot then assigns its UUID while holding the slot lock.
        snapshot = store.snapshot_managed_recording(
            store.audio_path, expected_recording_id=state.recording_id
        )
        if snapshot is None:
            if store.audio_path.is_file():
                raise OSError("The previous recording changed before it could be kept.")
            return
        if snapshot.status not in needs_copy:
            return
        recorded_at = self._managed_recording_time(snapshot.created_at)
        if snapshot.status == SKIPPED_RECORDING_STATUS:
            try:
                self._keep_skipped_recording_copy(
                    snapshot.audio_bytes,
                    snapshot.recording_id,
                    recorded_at,
                    snapshot.language_mode,
                )
            except OSError:
                self._logger.exception(
                    "Failed to keep skipped audio before rotation. Trying startup recovery."
                )
            else:
                return
        kept = self._write_unfinished_recording(
            snapshot.audio_bytes,
            snapshot.recording_id,
            recorded_at,
            snapshot.language_mode,
            verify_existing=True,
        )
        if kept is None:
            raise OSError("Could not keep the previous unfinished recording.")
        self._secured_recordings[snapshot.recording_id] = kept

    def _managed_recording_time(self, created_at: str) -> datetime:
        try:
            return datetime.fromisoformat(created_at).astimezone().replace(tzinfo=None)
        except ValueError:
            return datetime.fromtimestamp(  # noqa: DTZ006 (local recovery time)
                self._last_recording_store.audio_path.stat().st_mtime
            )

    def _keep_skipped_recording_copy(
        self, wav_bytes: bytes, recording_id: str, recorded_at: datetime, language: str
    ) -> Path:
        default_directory = default_recordings_dir(
            profile=self._last_recording_store.state_path.parent
        )
        directory = (
            Path(self._resolve_recordings_dir())
            if self._settings.save_all_recordings
            else default_directory
        )
        try:
            return save_kept_recording(
                directory,
                wav_bytes,
                recording_id=recording_id,
                recorded_at=recorded_at,
                language_mode=language,
                previous_directory=default_directory,
            )
        except OSError:
            if directory == default_directory:
                raise
            self._logger.warning("Could not save kept audio to %s", directory)
        return save_kept_recording(
            default_directory,
            wav_bytes,
            recording_id=recording_id,
            recorded_at=recorded_at,
            language_mode=language,
        )

    def _open_recording_language(self) -> str:
        """The language selection the open recording was started under: its
        own snapshot, the current selection when none was taken."""
        snapshot = (
            self._active_stream_settings
            if self._streaming_recording
            else self._active_batch_settings
        )
        return _settings_with_displayed_local_language(
            snapshot or self._settings
        ).language_mode

    def _persist_and_archive_recording(
        self,
        capture: AudioCapture | None,
        wav_bytes: bytes,
        language_mode: str,
        *,
        persist_audio: bool = True,
    ) -> tuple[bool, str]:
        """Give the archive the managed ID whenever these bytes reach the slot."""
        persisted = persist_audio and self._persist_last_recording_audio(
            wav_bytes, language_mode
        )
        if capture is None or not wav_bytes:
            return persisted, ""
        recording_id = self._last_persisted_recording_id if persisted else ""
        return persisted, self._save_recording_artifacts(
            capture, wav_bytes, recording_id=recording_id
        )

    def _save_recording_artifacts(
        self,
        capture: AudioCapture,
        wav_bytes: bytes,
        *,
        recording_id: str = "",
    ) -> str:
        if not wav_bytes:
            return ""

        if not self._settings.save_all_recordings:
            return ""

        if self._holds_no_signal(wav_bytes):
            # A muted or dead microphone recorded nothing worth keeping
            # (owner, 2026-11-24); the managed last recording still holds it.
            # A quiet recording with signal is archived, because the silence
            # gate can be wrong about quiet speech.
            self._logger.info(
                "recording_not_archived reason=no_signal bytes=%d", len(wav_bytes)
            )
            return ""

        try:
            root = self._resolve_recordings_dir()
            target_dir = os.path.abspath(root)
            os.makedirs(target_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")  # noqa: DTZ005 (local time on purpose: this names a file the user browses)
            name = f"recording_{stamp}_{recording_id}.wav"
            if not ARCHIVED_RECORDING_NAME_RE.fullmatch(name):
                name = f"recording_{stamp}.wav"
            path = os.path.join(target_dir, name)
            with self._audio_file_in_use(path):
                capture.save_wav(Path(path), wav_bytes)
                self._prune_recordings(target_dir, self._settings.recordings_max_count)
            return path
        except Exception:
            self._logger.exception("Failed to archive recording")
            return ""

    def _holds_no_signal(self, wav_bytes: bytes) -> bool:
        """Whether a recording is digital silence throughout: its loudest
        100 ms below `AUDIO_NO_SIGNAL_LEVEL`. Unmeasurable audio holds
        signal, so a recording is never dropped on a failed measurement."""
        try:
            level = measure_peak_windowed_rms(wav_bytes)
        except Exception:
            self._logger.exception("Failed to measure recording peak level")
            return False
        return level is not None and level < AUDIO_NO_SIGNAL_LEVEL

    @staticmethod
    def _archive_audio_key(path: str) -> str:
        """Use one identity for a file named through an archive junction."""
        try:
            resolved = os.path.realpath(path)
        except OSError:
            resolved = os.path.abspath(path)
        return os.path.normcase(resolved)

    @contextlib.contextmanager
    def _audio_file_in_use(self, path: str):
        """Keep the recordings count away from `path` while a transcription
        will read it (D2 of 2026-11-24): History's Retranscribe and Import
        wait in the one transcription lane, and a dictation ending meanwhile
        pruned the very file they were about to read."""
        key = self._archive_audio_key(path)
        with self._audio_files_in_use_lock:
            self._audio_files_in_use[key] = self._audio_files_in_use.get(key, 0) + 1
        try:
            yield
        finally:
            with self._audio_files_in_use_lock:
                left = self._audio_files_in_use.get(key, 1) - 1
                if left > 0:
                    self._audio_files_in_use[key] = left
                else:
                    self._audio_files_in_use.pop(key, None)

    def _audio_paths_still_needed(self) -> set[str]:
        """Normalized paths no prune may delete: files a queued or running
        import reads, and the file a live job's History entry will link."""
        with self._audio_files_in_use_lock:
            needed = set(self._audio_files_in_use)
        # The startup notice's worker prunes too; a copy of the registry, and
        # a retry when a job came or went during the copy.
        jobs: list[_TranscriptionJob] = []
        for _attempt in range(3):
            try:
                jobs = list(self._jobs.values())
                break
            except RuntimeError:
                continue
        for job in jobs:
            if job.source_audio_path and not job.aborting:
                needed.add(self._archive_audio_key(job.source_audio_path))
        return needed

    def _prune_recordings(self, directory: str, keep_count: int) -> None:
        """Keep the newest `keep_count` archived recordings in `directory`.

        Only the archive's own `recording_*.wav` files are counted and
        deleted, oldest first. Kept copies (`kept_*.wav`: the audio of a
        transcript with a gap or in a fallback language, which History links)
        and `unfinished_*` files are never touched: part of a kept copy was
        never transcribed, and an unfinished file may be a recording nobody
        transcribed (lead's decision 2026-11-25, taking back D3 of
        2026-11-24, which counted kept copies: with the limit at 1 the next
        recording deleted a gap's audio). A file a queued or running
        transcription still needs is skipped. The archive can temporarily
        exceed its limit while an older file is in use.
        """
        keep = int(keep_count or RECORDINGS_MAX_COUNT_UNLIMITED)
        if keep <= RECORDINGS_MAX_COUNT_UNLIMITED:
            # 0 is "keep every recording", so nothing is deleted at all. A
            # missing or negative count lands here too: erring towards keeping
            # the user's audio beats deleting all but the newest file.
            return
        try:
            names = os.listdir(directory)
        except OSError:
            return
        needed = self._audio_paths_still_needed()
        aged = []
        for name in names:
            if not ARCHIVED_RECORDING_NAME_RE.fullmatch(name):
                continue
            path = os.path.join(directory, name)
            try:
                aged.append((os.path.getmtime(path), path))
            except OSError:
                # Deleted since the listing (another prune, the user): one
                # file fewer to keep count of, not a reason to stop.
                continue
        aged.sort()
        for _mtime, path in aged[:-keep]:
            key = self._archive_audio_key(path)
            with self._audio_files_in_use_lock:
                if key in needed or key in self._audio_files_in_use:
                    self._logger.info("recording_prune_skipped_in_use path=%s", path)
                    continue
                try:
                    os.remove(path)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    self._logger.warning(
                        "recording_prune_failed path=%s error=%s", path, exc
                    )

    def _reset_streaming_state(self, *, keep_finalize_token: int | None = None) -> None:
        """Clear the streaming session, leaving its text for a named finalize.

        Everything else here is about a runtime that is going away -- retiring
        the handshake, stopping the focus poll, dropping preconnect audio --
        and must run either way. The exception is a finalize that is still in
        flight: it will be measured against `committed_text` and delivered
        through the branch `_active_session_mode` selects, so wiping those two
        while it runs is what turned a dying socket into either a lost
        dictation or one pasted a second time on top of the live-inserted text.
        """
        self._focus_poll_timer.stop()
        # Retire any handshake still in flight. Bumping the generation is what
        # stops a late flush from pushing this session's audio into the next
        # one, and stops its completion signal from touching the overlay.
        # This is the only retirement on the normal road: the stop hands the
        # handshake to the finalize worker and leaves it running, so that the
        # buffered audio still reaches the provider before `stop_stream()`.
        self._stream_connect_generation += 1
        self._stream_finalize_pending = False
        # The session is over, so its identity stops matching: a provider that
        # fires `on_error` from here on is answering for a session nobody owns.
        self._retire_published_stream_partial()
        with self._stream_preconnect_lock:
            self._stream_preconnect_chunks = None
            self._stream_preconnect_dropped = False
            # Not the recorded handshake failures: each belongs to the
            # finalize that joined its handshake, which may still be parked
            # in that join while this reset runs from a cancel.
        self._stream_abort_requested = False
        self._stream_chunk_push_failure = ""
        self._stream_insertion_suspended = False
        self._stream_insert_held = False
        self._stream_insert_failures = 0
        if keep_finalize_token is None:
            self._stream_text_state.reset()
            self._active_session_mode = "batch"
            self._stream_insert_ambiguous = False
            self._stream_kept_paste = None
        self._active_batch_settings = None
        self._streaming_recording = False
        self._target_window_handle = None
        self._target_focus_signature = None
        self._recording_started_after_paste = None
        self._stream_waits_for_paste_pace = False
        if keep_finalize_token is not None:
            self._stream_kept_finalize_token = keep_finalize_token
        self._release_stream_held_repaste()

    def _stream_still_delivering(self) -> bool:
        """Whether a streaming dictation may still paste into its window:
        the stream itself, or the finalize its runtime failure left in
        flight, whose tail is still to come."""
        if self._streaming_recording:
            return True
        token = self._stream_kept_finalize_token
        job = self._jobs.get(token) if token is not None else None
        return job is not None and not job.aborting

    def _release_stream_held_repaste(self) -> None:
        """Let a re-paste held for a stream go once the stream is over.

        The pace timer runs it on the next turn of the event loop, after
        whatever the stream's end still paints and pastes, and after the
        restore window of the stream's own last paste. Called when the
        streaming state is reset and when a job ends, since a failure's
        pending finalize ends later than the reset.
        """
        pending = self._pending_repaste
        if (
            pending is not None
            and pending.after_stream
            and not self._stream_still_delivering()
            and not self._paste_pace_timer.isActive()
        ):
            self._paste_pace_timer.start(_pace_ms(self._paste_pace_wait_s()))

    @property
    def _stream_committed_text(self) -> str:
        return self._stream_text_state.committed_text

    @_stream_committed_text.setter
    def _stream_committed_text(self, value: str) -> None:
        self._stream_text_state.committed_text = str(value or "")

    @property
    def _stream_live_text(self) -> str:
        return self._stream_text_state.live_text

    @_stream_live_text.setter
    def _stream_live_text(self, value: str) -> None:
        self._stream_text_state.live_text = str(value or "")

    @property
    def _stream_last_partial_text(self) -> str:
        return self._stream_text_state.last_partial_text

    @_stream_last_partial_text.setter
    def _stream_last_partial_text(self, value: str) -> None:
        self._stream_text_state.last_partial_text = str(value or "")

    def _transcription_runtime_active(self) -> bool:
        """Whether the cached transcriber runtime is in use by a live session.

        True while a recording capture, an in-progress recording start, an
        active stream, or an in-flight transcription still holds the cached
        transcriber. Callers use this to avoid closing that runtime out from
        under an active worker/stream.
        """
        return (
            self._audio_capture is not None
            or self._recording_start_in_progress
            or self._streaming_recording
            or self._transcriber_runtime_in_use.is_set()
        )

    def _reset_transcriber_cache(self) -> None:
        """Close the cache now when idle, otherwise defer until lease release."""
        if not self._transcriber_runtime_lock.acquire(blocking=False):
            with self._transcriber_runtime_state_lock:
                self._pending_transcriber_cache_reset = True
            return
        try:
            self._reset_transcriber_cache_locked()
        finally:
            self._transcriber_runtime_lock.release()

    def _reset_transcriber_cache_locked(self) -> None:
        """Close the cache while the caller owns the runtime admission lock."""
        with self._transcriber_cache_lock:
            cached = self._transcriber_cache
            # Detached before it is closed. `_close_cached_transcriber`
            # swallows `Exception` but not `BaseException`, and with the close
            # in front a runtime that could not be closed stayed *in the
            # cache*: every later acquisition handed back the same dead object
            # and tried to close it again, so one failure made the app
            # permanently unable to transcribe instead of failing once. This
            # is also the only eviction a replaced API key gets -- the cache
            # key is unchanged there -- so a runtime holding a revoked
            # credential went on serving requests.
            self._transcriber_cache = None
            self._transcriber_cache_key = None
            self._close_cached_transcriber(cached)
        with self._transcriber_runtime_state_lock:
            self._pending_transcriber_cache_reset = False

    def _acquire_transcriber_runtime(
        self,
        settings: AppSettings,
        *,
        allow_isolated: bool = True,
    ) -> _TranscriberRuntimeLease:
        """Lease the shared cache or build an isolated overlapping runtime.

        Waiting for the shared cache on a normal request would freeze the Qt
        thread when a new stream starts while an older batch job is finishing.
        Such overlapping work receives a close-on-release runtime. Preload
        workers opt out and wait off-thread so a successful preload remains in
        the shared cache.
        """
        settings = _settings_with_displayed_local_language(settings)
        owns_shared_lock = self._transcriber_runtime_lock.acquire(
            blocking=not allow_isolated
        )
        if owns_shared_lock:
            if self._shutdown_started:
                self._transcriber_runtime_lock.release()
                raise TranscriptionCanceled("Application shutdown is in progress.")
            # The guard spans every statement between taking the lock and
            # handing it to a lease, not just the load. The increment used to
            # sit above the `try` and the lease construction below it, so a
            # raise in either -- `_increment_transcriber_runtime_count` takes
            # its own lock, and the lease is a constructor -- stranded exactly
            # what the guard exists to protect.
            incremented = False
            try:
                self._increment_transcriber_runtime_count()
                incremented = True
                with self._transcriber_runtime_state_lock:
                    reset_pending = self._pending_transcriber_cache_reset
                if reset_pending:
                    self._reset_transcriber_cache_locked()
                transcriber = self._get_or_create_transcriber(settings)
                close_on_release = (
                    settings.engine == DEFAULT_ENGINE
                    and settings.model_size in LOCAL_WEBGPU_MODEL_SIZES
                    and not bool(getattr(settings, "keep_onnx_model_loaded", False))
                )
                return _TranscriberRuntimeLease(
                    self,
                    transcriber,
                    owns_shared_lock=True,
                    close_on_release=close_on_release,
                    holds_interpreter=_runtime_holds_interpreter(settings),
                )
            except BaseException:
                # BaseException, not Exception: this arm only undoes its own
                # bookkeeping and re-raises, so nothing is swallowed, and
                # missing one strands `_transcriber_runtime_lock` for the
                # process lifetime -- every later preload and import blocks
                # forever and `_transcription_runtime_active()` stays True.
                # `finally`, like the isolated arm below: the decrement is
                # the riskier of the two and it came first, so a raise from it
                # stranded the admission lock for the process lifetime -- the
                # outcome this arm exists to make impossible.
                try:
                    if incremented:
                        self._decrement_transcriber_runtime_count()
                finally:
                    self._transcriber_runtime_lock.release()
                raise

        if self._shutdown_started:
            raise TranscriptionCanceled("Application shutdown is in progress.")
        incremented = False
        # An isolated runtime nobody else can reach: unlike the shared arm
        # above, whose transcriber stays in the cache and is still valid for
        # the next caller, this one is owned by the lease that is about to be
        # built. If that construction raises, nothing else holds a reference,
        # so a Node child process or an ONNX session would stay alive with no
        # way to close it. Cleared as soon as an owner exists.
        orphan = None
        try:
            self._increment_transcriber_runtime_count()
            incremented = True
            transcriber = create_transcriber(settings, secret_store=self._secret_store)
            orphan = transcriber
            if self._shutdown_started:
                # Cleared *before* the close, not after. `_close_cached_transcriber`
                # swallows `Exception` but not `BaseException`, so with the clear
                # below it the except arm saw `orphan` still set and closed the
                # same runtime a second time. What that costs is the double close
                # itself and the original failure, which the second close's
                # exception replaced on its way out. It does not cost the
                # `TranscriptionCanceled` below: a close that raises skips that
                # `raise` either way, so the caller sees a close error in both
                # shapes -- with this clear it sees the first one.
                orphan = None
                self._close_cached_transcriber(transcriber)
                raise TranscriptionCanceled("Application shutdown is in progress.")
            lease = _TranscriberRuntimeLease(
                self,
                transcriber,
                owns_shared_lock=False,
                close_on_release=True,
                holds_interpreter=_runtime_holds_interpreter(settings),
            )
            orphan = None
            return lease
        except BaseException:
            # See the shared-lock arm above: cleanup-and-re-raise, so the
            # broader catch cannot hide anything. No lock to give back here --
            # this arm never took one -- but the runtime count still gates
            # `_transcription_runtime_active()`, which blocks every deferred
            # cache reset while it reads True. The close is in its own `try`
            # so that a runtime which fails to close cannot also skip the
            # decrement and strand that gate.
            try:
                if orphan is not None:
                    self._close_cached_transcriber(orphan)
            finally:
                if incremented:
                    self._decrement_transcriber_runtime_count()
            raise

    def _track_interpreter_holding_lease(
        self, lease: _TranscriberRuntimeLease, *, live: bool
    ) -> None:
        with self._transcriber_runtime_state_lock:
            leases = self._interpreter_holding_leases
            if live:
                leases.append(lease)
            else:
                self._interpreter_holding_leases = [
                    held for held in leases if held is not lease
                ]

    def _paste_may_be_announced(self) -> bool:
        """Whether a pasted transcript may be announced for a read receipt.

        The announced text is handed out by a Python callback
        (`clipboard_owner`), so the program that asks waits for the
        interpreter lock. Not while a preload, a job or a stream holds a
        runtime that may keep it (`_TranscriberRuntimeLease
        .may_hold_interpreter`): such a paste is written plainly and has
        no receipt (`TextInserter.set_offer_gate`).
        """
        with self._transcriber_runtime_state_lock:
            leases = tuple(self._interpreter_holding_leases)
        return not any(lease.may_hold_interpreter() for lease in leases)

    def _increment_transcriber_runtime_count(self) -> None:
        with self._transcriber_runtime_state_lock:
            self._transcriber_runtime_active_count += 1
            self._transcriber_runtime_in_use.set()

    def _decrement_transcriber_runtime_count(self) -> None:
        with self._transcriber_runtime_state_lock:
            self._transcriber_runtime_active_count = max(
                0,
                self._transcriber_runtime_active_count - 1,
            )
            if self._transcriber_runtime_active_count == 0:
                self._transcriber_runtime_in_use.clear()

    def _release_transcriber_runtime(self, *, owns_shared_lock: bool) -> None:
        """Release a runtime lease and apply resets deferred behind the cache."""
        try:
            if owns_shared_lock:
                with self._transcriber_runtime_state_lock:
                    reset_pending = self._pending_transcriber_cache_reset
                if reset_pending or self._shutdown_started:
                    self._reset_transcriber_cache_locked()
        finally:
            try:
                if owns_shared_lock:
                    self._transcriber_runtime_lock.release()
            finally:
                # Nested, so a failing lock release cannot also skip the
                # decrement: the count gates `_transcription_runtime_active()`,
                # which blocks every deferred cache reset while it reads True.
                self._decrement_transcriber_runtime_count()
        if owns_shared_lock:
            # A reset requester can set the pending flag after the pre-release
            # check but before the admission lock is dropped. Recheck through
            # the normal non-blocking path so shutdown cannot strand the cache.
            with self._transcriber_runtime_state_lock:
                reset_pending = self._pending_transcriber_cache_reset
            if reset_pending or self._shutdown_started:
                self._reset_transcriber_cache()

    def _reset_resume_sensitive_transcriber_cache(self) -> bool:
        """Close an idle cached ONNX/WebGPU runtime; True when one was taken."""
        if self._transcription_runtime_active():
            self._logger.info(
                "System resume detected during an active session; keeping "
                "current transcriber runtime."
            )
            return False

        if not self._transcriber_runtime_lock.acquire(blocking=False):
            self._logger.info(
                "System resume detected during an active shared runtime; keeping "
                "the current transcriber cache."
            )
            return False
        try:
            with self._transcriber_cache_lock:
                cached = self._transcriber_cache
                cache_key = self._transcriber_cache_key
                cached_model = str(getattr(cached, "model_size", "") or "")
                cached_device = str(getattr(cached, "runtime_device", "") or "")
                # By name: an inserted field would silently move a positional
                # read onto the wrong value and stop this teardown from firing.
                cache_model = str(getattr(cache_key, "model_size", "") or "")
                should_reset = cached is not None and (
                    cached_model in LOCAL_WEBGPU_MODEL_SIZES
                    or cache_model in LOCAL_WEBGPU_MODEL_SIZES
                )
                if not should_reset:
                    return False
                self._logger.info(
                    "System resume detected; closing cached ONNX/WebGPU runtime "
                    "model=%s device=%s so GPU backends are recreated.",
                    cached_model or cache_model,
                    cached_device or "unknown",
                )
                # Detached first, for the reason in
                # `_reset_transcriber_cache_locked`: a close that raises must
                # not leave the dead runtime in the cache.
                self._transcriber_cache = None
                self._transcriber_cache_key = None
                self._close_cached_transcriber(cached)
                return True
        finally:
            self._transcriber_runtime_lock.release()

    def handle_system_resume(self) -> None:
        """Refresh Windows integrations and drop GPU runtimes after resume.

        The three steps are independent, so each is reported on its own: with
        them in one unguarded sequence a failing cache reset also cost the
        warm-microphone restart, and the next recording then attached to a
        stream opened against a device that no longer exists.
        """
        try:
            self.refresh_hotkey_registration()
        except BaseException:
            self._logger.exception("Failed to refresh hotkeys after resume")
        closed_runtime = False
        try:
            closed_runtime = bool(self._reset_resume_sensitive_transcriber_cache())
        except BaseException:
            self._logger.exception("Failed to reset the runtime cache after resume")
        try:
            # Only to undo this close: a model that was not loaded -- its
            # download canceled or failed, never preloaded -- is not fetched
            # or loaded because the PC woke up.
            if closed_runtime:
                self._schedule_resume_preload()
        except BaseException:
            self._logger.exception("Failed to plan the model load after resume")
        # Audio devices commonly change identity across suspend; reopen the
        # warm stream so the next recording does not attach to a dead one.
        try:
            self._restart_warm_microphone_stream_after_resume()
        except BaseException:
            self._logger.exception("Failed to restart the warm microphone after resume")

    def _resume_preload_wanted(self) -> bool:
        """Whether a wake should load the selected local model again.

        Only a kept Cohere/Granite runtime is closed by a resume, and only
        "Keep ONNX model loaded" keeps one between dictations: without it the
        runtime ends after every job, so there is nothing to hold ready.
        """
        settings = self._settings
        return (
            not self._shutdown_started
            and settings.engine == DEFAULT_ENGINE
            and settings.model_size in LOCAL_WEBGPU_MODEL_SIZES
            and bool(getattr(settings, "keep_onnx_model_loaded", False))
        )

    def _schedule_resume_preload(self) -> None:
        """Plan the background load that undoes the resume's runtime close.

        On a timer, not at once: the GPU driver may not be back in the first
        moment after the wake. Several resume notifications for one wake
        restart the timer and the attempt budget; the timer's slot decides
        whether anything is missing by then.
        """
        if not self._resume_preload_wanted():
            return
        self._resume_preload_attempts_left = RESUME_PRELOAD_MAX_ATTEMPTS
        self._resume_preload_timer.start(RESUME_PRELOAD_DELAY_MS)

    @QtCore.Slot()
    def _run_resume_preload(self) -> None:
        """Start one attempt of the post-resume load, if one is still needed.

        A dictation that comes first does not wait for this: it loads at
        first use as before, and the runtime it leaves in the cache makes
        this a no-op. A preload of the same runtime that is already running
        (a second resume, a settings save) is left alone, and the budget is
        kept for the case that it fails.
        """
        if self._resume_preload_attempts_left <= 0:
            return
        if not self._resume_preload_wanted():
            self._resume_preload_attempts_left = 0
            return
        if self._matching_model_preload_running(self._settings):
            return
        if not self._local_model_preload_needed(self._settings):
            self._resume_preload_attempts_left = 0
            return
        self._resume_preload_attempts_left -= 1
        self._logger.info(
            "resume_preload_started model=%s attempt=%d/%d",
            self._settings.model_size,
            RESUME_PRELOAD_MAX_ATTEMPTS - self._resume_preload_attempts_left,
            RESUME_PRELOAD_MAX_ATTEMPTS,
        )
        self._start_local_model_preload(after_resume=True)

    def _close_cached_transcriber(self, transcriber) -> None:
        if transcriber is None or not hasattr(transcriber, "close"):
            return
        try:
            transcriber.close()
        except Exception:
            self._logger.exception("Failed to close cached transcriber")

    def _next_request_token(self) -> int:
        self._request_token_counter += 1
        return self._request_token_counter

    def _store_request_audio(
        self,
        request_token: int,
        wav_bytes: bytes,
        settings: AppSettings,
    ) -> None:
        self._request_audio_by_token[request_token] = (
            bytes(wav_bytes),
            replace(settings),
        )

    def _selected_model_name(self, settings: AppSettings) -> str:
        field = _ENGINE_MODEL_FIELDS.get(settings.engine)
        if field is None:
            return settings.model_size
        return str(getattr(settings, field, "") or "")

    def _current_last_recording_id(self) -> str:
        try:
            state = self._last_recording_store.load()
        except Exception:
            self._logger.exception("Failed to load last recording state")
            return ""
        if state is None:
            return ""
        return str(
            getattr(state, "recording_id", "") or getattr(state, "created_at", "")
        ).strip()

    def _append_transcript_history(
        self,
        text: str,
        settings: AppSettings,
        mode: str,
        *,
        source_recording_id: str | None = None,
        source_audio_path: str = "",
    ) -> TranscriptHistoryEntry | None:
        if not text.strip():
            return None
        try:
            source_id = (
                self._current_last_recording_id()
                if source_recording_id is None
                else source_recording_id
            )
            entry = TranscriptHistoryEntry.new(
                text=text,
                engine=settings.engine,
                model=self._selected_model_name(settings),
                mode=mode,
                source_recording_id=source_id,
                source_audio_path=source_audio_path,
            )
            audio_link = (
                self._history_store.guard_recording_audio_link(Path(source_audio_path))
                if source_audio_path
                and Path(source_audio_path).absolute().parent
                == self._unfinished_recording_store.directory.absolute()
                else contextlib.nullcontext()
            )
            with audio_link:
                saved = self._history_store.add_entry(
                    entry, self._committed_history_limit
                )
            if saved is False:
                self._logger.warning(
                    "History retention did not keep the new transcript"
                )
                return None
        except Exception:
            self._logger.exception("Failed to append transcript history")
            return None
        # A worker can evict this entry between the commit and the
        # caller assigning it to the job or displayed transcript.
        if (
            QtCore.QThread.currentThread() == self.thread()
            and entry in self._apply_history_trims()
        ):
            return None
        return entry

    def _queue_history_trim(self, trimmed: tuple[TranscriptHistoryEntry, ...]) -> None:
        """Called by the appender, which may be an import worker."""
        if self._shutdown_started:
            return
        with self._history_trims_lock:
            self._pending_history_trims.extend(trimmed)
        self.history_append_trimmed.emit()

    @QtCore.Slot()
    def _apply_history_trims(self) -> list[TranscriptHistoryEntry]:
        """Drain committed trims before a queued Qt signal or a paste action."""
        with self._history_trims_lock:
            trimmed, self._pending_history_trims = self._pending_history_trims, []
        if trimmed and not self._shutdown_started:
            self._forget_trimmed_paste_history(trimmed)
        return trimmed

    def _forget_trimmed_paste_history(
        self, trimmed: Sequence[TranscriptHistoryEntry]
    ) -> None:
        """Keep live recovery text when retention removed a History part."""

        def retained(
            entry: TranscriptHistoryEntry | None,
        ) -> TranscriptHistoryEntry | None:
            return None if entry in trimmed else entry

        def retained_parts(
            parts: tuple[tuple[TranscriptHistoryEntry | None, str], ...],
        ) -> tuple[tuple[TranscriptHistoryEntry | None, str], ...]:
            return tuple((retained(entry), text) for entry, text in parts)

        results = {
            self._shown_repaste_result,
            self._delivered_repaste_result,
            self._insert_action_fallback_result,
        }
        held = self._pending_repaste
        if held is not None:
            display_entry = held.display_entry
            if isinstance(display_entry, TranscriptHistoryEntry):
                display_entry = retained(display_entry)
            self._pending_repaste = replace(
                held,
                display_entry=display_entry,
                whole_entry=retained(held.whole_entry),
            )
            results.add(held.fallback_result)
        for check_id, check in self._paste_checks.items():
            parts = retained_parts(check.parts)
            entry = retained(check.history_entry)
            if parts != check.parts or entry is not check.history_entry:
                self._paste_checks[check_id] = replace(
                    check, history_entry=entry, parts=parts
                )
            results.add(check.fallback_result)
        for row in self._undelivered_inserts:
            row.parts = retained_parts(row.parts)
            results.add(row.fallback_result)
        for job in self._jobs.values():
            job.history_entry = retained(job.history_entry)
        for result in results:
            if result is not None:
                result.group_parts = retained_parts(result.group_parts)

        self._last_history_entry = retained(self._last_history_entry)
        self._insert_action_entry = retained(self._insert_action_entry)
        if self._delivered_after_shown is not None:
            text, entry = self._delivered_after_shown
            self._delivered_after_shown = (text, retained(entry))
        self._update_not_inserted_badge()

    def _committed_history_limit(self) -> int:
        load = getattr(self._settings_store, "load_for_edit", None)
        if load is None:
            return self._settings.history_max_items
        try:
            return load().history_max_items
        except OSError:
            # Save the completed text with no trimming until the actual
            # retention preference can be read again.
            return 0

    @property
    def _last_transcript(self) -> str:
        return self._shown_transcript

    @_last_transcript.setter
    def _last_transcript(self, text: str) -> None:
        # A newly shown transcript is also the newest delivered text, so a
        # background delivery recorded before it no longer decides what the
        # re-paste pastes. Every writer -- the foreground result, a rescued
        # partial, an edit, a takeover -- goes through here.
        self._transcript_delivery_revision += 1
        self._shown_transcript = text
        self._shown_stream_partial = False
        self._shown_owner = object()
        self._shown_repaste_result = _RepasteResult()
        self._delivered_repaste_result: _RepasteResult | None = None
        self._shown_append_delivery: object | None = None
        self._delivered_append_delivery: object | None = None
        self._shown_transcript_created_at: datetime | None = None
        self._delivered_created_at: datetime | None = None
        self._delivered_after_shown = None
        self._shown_transcript_token = None
        self._shown_transcript_row = None

    def _set_last_transcript(
        self,
        text: str,
        entry: TranscriptHistoryEntry | None,
        *,
        created_at: datetime | None = None,
        is_rescued_stream_partial: bool = False,
    ) -> None:
        """Move the overlay's transcript and its Edit target together.

        `_last_transcript` is what Copy and the re-paste act on and
        `_last_history_entry` is what Edit writes to; a writer that moves one
        without the other makes Edit offer one dictation's text and save it
        into another's entry. Use `None` if history refused the write or the
        shown text has no single entry (a coalesced queue paste).
        """
        self._last_transcript = text
        self._last_history_entry = entry
        self._shown_transcript_created_at = created_at or datetime.now().astimezone()
        # A rescued partial may contain words already pasted live. Protect
        # the Copy result at Quit without creating an Insert offer or row.
        self._shown_stream_partial = is_rescued_stream_partial and bool(text.strip())

    def _mark_last_recording_completed(
        self,
        job: _TranscriptionJob | None,
        text: str,
        *,
        delivered: bool = True,
    ) -> None:
        """Complete the last recording only while it is still the job's own.

        A transcript carrying a gap marker -- a part of a split remote
        recording that held sound came back empty (`transcribe_in_parts`) --
        keeps its audio: the marker tells the user to listen to that stretch,
        and with `keep_after_success` off a completed recording is deleted.
        The audio is normally a copy in the recordings folder that the History
        entry links (`_keep_audio_of_a_delivery`, `audio_copied`), and the
        recording completes as usual. Where no copy is linked -- it could not
        be written, or the History write that would link it was refused
        (`history_refused`) -- the recording is marked failed instead, which
        keeps it reachable from Import until the next dictation replaces it.
        The same holds for a fallback retry: its transcript is in another
        language than the speech, and completing the recording with no linked
        copy would delete the only audio it could be redone from.

        An ordinary transcript completes because its text reached the user: it
        was pasted, or it is in History. With `delivered` False (the paste
        failed) and the History write refused, the text exists only in memory
        (the not-inserted rows), so the recording is kept like a gap's.

        A job records the managed recording's id when it is registered. An
        older job that finishes after a newer recording was stored -- the
        newer one silence-gated, so nothing retargeted the active token --
        used to mark that newer recording completed, which with
        `keep_after_success` off deletes the audio the gate had just
        promised to keep. A job with no id -- bytes the store never
        received, or a slot it could not name -- marks nothing
        (`marks_last_recording`, derived from the id at registration since
        wave 18; an empty id used to keep the unconditional write); no job
        at all is the unconditional write.
        """
        if (
            job is not None
            and job.corrections_removed_all
            and not job.needs_audio_for(text)
        ):
            # A deliberately empty result has no History row to retire the
            # temporary WAV that protected this job when the slot moved on.
            self._release_secured_recording(
                job.source_recording_id,
                still_needed_for_retry=self._recording_still_pending(
                    job.source_recording_id, excluding=job.token
                ),
            )
        if job is not None and not job.marks_last_recording:
            return
        keep_message = ""
        if job is not None and job.stream_incomplete_reason:
            keep_message = job.stream_incomplete_reason
        elif transcript_has_gap(text):
            keep_message = _GAP_KEPT_RECORDING_MESSAGE
        elif job is not None and job.language_fallback_from:
            keep_message = _LANGUAGE_FALLBACK_KEPT_RECORDING_MESSAGE
        elif job is not None and job.history_refused and not delivered:
            keep_message = _UNSAVED_AND_UNDELIVERED_KEPT_RECORDING_MESSAGE
        if keep_message and (
            job is None or not job.audio_copied or job.history_refused
        ):
            # No linked copy, so the managed recording is the only audio.
            self._mark_last_recording_failed(job, keep_message)
            return
        expected = job.source_recording_id if job is not None else None
        try:
            self._last_recording_store.mark_completed(
                expected_recording_id=expected or None
            )
        except Exception:
            self._logger.exception("Failed to finalize last recording state")

    @staticmethod
    def _language_fallback_labels(job: _TranscriptionJob) -> tuple[str, str]:
        """The language a fallback retry ran in and the one its recording was
        made in, as the pickers spell them."""
        ran = job.settings.language_mode
        recorded = job.language_fallback_from
        return (
            LANGUAGE_MODE_LABELS.get(ran, ran),
            LANGUAGE_MODE_LABELS.get(recorded, recorded),
        )

    def _keep_audio_of_a_delivery(
        self, job: _TranscriptionJob, *, archive: bool = True
    ) -> None:
        """Keep the audio of a transcript the user may need the recording for,
        and link it from the History entry the result is about to get.

        A transcript can carry a gap marker, which names
        a stretch the user may need to listen to or have transcribed again. The
        recording can also come from a stream that ended before the provider
        finished. A fallback retry (`language_fallback_from`) qualifies too: the recorded
        language was not offered, so the transcript is in another language than
        the speech, and the user may want the recording transcribed again in
        the right one; the tray is told once the entry exists
        (`_announce_language_fallback`).

        The managed recording cannot be that copy: it is one slot, which the
        next dictation replaces, and the next start completes -- deleting the
        WAV -- when its transcript is already in History. The copy goes where
        retained audio goes, the recordings folder: saved as an unfinished
        recording and moved there as a kept copy (`kept_...`), the way
        `_retain_unfinished_audio` keeps one. It is made even when "Archive
        every recording" already linked the archive's file (owner's decision
        2026-10-23); "Keep Recordings" never deletes a kept copy, because part
        of its recording returned no text. `job.source_audio_path` links the
        copy from History, where Retranscribe can choose a language. Quit
        links the durable WAV in the unfinished store to avoid opening the
        configured archive during recovery. A job with no recording id gets
        one of its own because the unfinished store needs one. The language tag is
        the recorded one, else the job's own selection, as the quit road tags
        it. Where the copy cannot be written nothing is linked
        (`job.audio_copied` stays False, also when the archive's file is
        linked), and the managed recording stays the kept audio
        (`_mark_last_recording_completed`).
        """
        kept = ""
        payload = self._request_audio_by_token.get(job.token)
        if payload is not None:
            kept = self._keep_audio_with_transcript(
                payload[0],
                recording_id=job.source_recording_id or uuid4().hex,
                recorded_at=job.created_at,
                language_mode=(
                    job.language_fallback_from
                    or self._recorded_language_by_recording_id.get(
                        job.source_recording_id
                    )
                    or job.settings.language_mode
                ),
                archive=archive,
            )
            if kept:
                job.source_audio_path = kept
                job.audio_copied = True
        self._logger.info(
            "transcript_audio_kept token=%d recording_id=%s fallback_from=%s "
            "language=%s kept=%s",
            job.token,
            job.source_recording_id or "n/a",
            job.language_fallback_from or "n/a",
            job.settings.language_mode,
            kept or "no",
        )

    def _after_the_history_write(
        self, job: _TranscriptionJob | None, entry: TranscriptHistoryEntry | None
    ) -> None:
        """What both delivery roads do once their History write was tried:
        remember a refusal on the job, settle the audio copy a refusal leaves
        without an entry, and tell the tray about a fallback retry."""
        if job is not None:
            job.history_refused = entry is None
            delivery_audio, job.delivery_audio = job.delivery_audio, b""
            if entry is None and job.audio_copied:
                self._settle_the_audio_copy_of_an_unsaved_transcript(job)
            if entry is None:
                self._secure_audio_of_an_unsaved_transcript(job, delivery_audio)
            needs_audio = entry is None or job.needs_audio_for(entry.text)
            if entry is not None and not needs_audio and not job.audio_copied:
                # The complete transcript is in History and needs no audio:
                # the durable copy written when the slot moved on is no
                # longer the only way back to it. Kept otherwise: a refused
                # write (the text is only in memory), a gap or fallback
                # transcript whose copy could not be made (the secured file
                # may be its only audio), and a copy History links, which
                # left the registry when it was taken.
                self._release_secured_recording(
                    job.source_recording_id, linked_path=entry.source_audio_path
                )
        self._announce_language_fallback(job, entry)

    def _secure_audio_of_an_unsaved_transcript(
        self, job: _TranscriptionJob, wav_bytes: bytes
    ) -> None:
        """A refused History write leaves the text only in memory (a paste,
        perhaps still waiting), so the recording counts as not transcribed:
        its audio goes to the unfinished store now, before the next stop can
        overwrite the managed slot that still holds it (review 2026-11-25: a
        gap transcript pasted while History refused it kept no audio
        anywhere once the slot moved on). Skipped where a file already holds
        it (secured earlier, or a copy that stayed). The next start offers
        it; nothing in the session releases it."""
        recording_id = job.source_recording_id
        if not recording_id or not wav_bytes:
            return
        secured = self._secured_recordings.get(recording_id)
        if (secured is not None and secured.is_file()) or (
            job.audio_copied and job.source_audio_path
        ):
            return
        path = self._write_unfinished_recording(
            wav_bytes,
            recording_id,
            job.created_at,
            self._recorded_language_by_recording_id.get(recording_id)
            or job.settings.language_mode,
            verify_existing=True,
        )
        if path is None:
            if not self._shutdown_started:
                self.busy_overlay_error.emit(
                    "A recording whose transcript could not be saved to History "
                    "could not be saved to "
                    f"{self._unfinished_recording_store.directory} either (see the "
                    "log); a crash or the next recordings lose its audio."
                )
            return
        self._secured_recordings[recording_id] = path

    def _settle_the_audio_copy_of_an_unsaved_transcript(
        self, job: _TranscriptionJob
    ) -> None:
        """The History write was refused, so the copy `_keep_audio_of_a_delivery`
        made is linked by no entry, and the managed recording is marked failed
        (kept, reachable from Import, offered by the next start). What becomes
        of the copy depends on the store's answer to that mark
        (`_drop_unlinked_audio_copy`)."""
        marked = self._mark_last_recording_failed(job, _TRANSCRIPT_NOT_SAVED_REASON)
        job.source_audio_path = self._drop_unlinked_audio_copy(
            job.source_audio_path, slot_keeps_audio=marked
        )
        job.audio_copied = bool(job.source_audio_path)

    def _drop_unlinked_audio_copy(
        self, copy_path: str, *, slot_keeps_audio: bool
    ) -> str:
        """What to do with a copy of a transcript's audio that no History entry
        links, because its write was refused. Where the copy is now, "" when
        it was deleted.

        Nothing in the app leads to such a file and it waits for the recordings
        count, so it would stay as an unknown file (and a later import of the same
        recording adds a numbered second one). Where the managed recording
        keeps the audio (`slot_keeps_audio`: the store took the failed mark)
        the copy is deleted. Where it does not -- a newer
        recording replaced it in the slot, or the job has no recording id --
        the copy is the only audio left and stays, its path in the log -- as
        an unfinished recording (`UnfinishedRecordingStore.take_back`), which
        the next start offers: its transcript is in no History entry, so it
        is no kept copy (lead's decision 2026-11-25)."""
        if not slot_keeps_audio:
            try:
                with self._history_store.change_recovery_audio(Path(copy_path)):
                    copy_path = os.path.abspath(
                        self._unfinished_recording_store.take_back(Path(copy_path))
                    )
            except FileNotFoundError:
                return ""
            except OSError:
                self._logger.exception(
                    "Failed to return a recording copy to the unfinished "
                    "recordings folder. path=%s",
                    copy_path,
                )
            self._logger.warning(
                "The only copy of a recording whose transcript could not be "
                "saved to History is kept. path=%s",
                copy_path,
            )
            return copy_path
        try:
            with self._history_store.change_recovery_audio(Path(copy_path)):
                Path(copy_path).unlink(missing_ok=True)
        except FileNotFoundError:
            return ""
        except OSError:
            self._logger.exception(
                "Failed to delete the audio copy of a transcript that could "
                "not be saved to History. path=%s",
                copy_path,
            )
            return copy_path
        self._logger.info("transcript_audio_copy_dropped path=%s", copy_path)
        return ""

    def _announce_language_fallback(
        self, job: _TranscriptionJob | None, entry: TranscriptHistoryEntry | None
    ) -> None:
        """Tell the tray what a fallback retry ran in and what became of its
        audio, after its History write was tried: the sentence about
        Retranscribe in History is true only when `entry` exists.

        With no copy -- never made, or deleted because the managed recording
        keeps the audio of a transcript History refused -- the managed
        recording is the only audio, so it is marked failed here, and the
        store's answer decides what the line says: a newer recording replaced
        the slot when the retry finished behind it, and then nothing of this
        audio is kept (the retry's own bytes are retired with the delivery)."""
        if job is None or not job.language_fallback_from:
            return
        ran, recorded = self._language_fallback_labels(job)
        if not job.audio_copied:
            marked = self._mark_last_recording_failed(
                job, _LANGUAGE_FALLBACK_KEPT_RECORDING_MESSAGE
            )
            unsaved = "The transcript could not be saved to History (see the log)"
            until = (
                "the last recording is kept only until the next dictation or restart."
            )
            if entry is None and marked:
                outcome = f"{unsaved}; {until}"
            elif entry is None:
                outcome = f"{unsaved}, and the audio could not be kept."
            elif marked:
                outcome = f"The audio could not be copied (see the log); {until}"
            else:
                outcome = "The audio could not be kept (see the log)."
        elif entry is None:
            in_unfinished_folder = Path(job.source_audio_path).parent == Path(
                os.path.abspath(self._unfinished_recording_store.directory)
            )
            folder = (
                "unfinished recordings folder"
                if in_unfinished_folder
                else "recordings folder"
            )
            outcome = (
                f"The audio is kept in the {folder}, but its transcript "
                "could not be saved to History (see the log)."
            )
        else:
            outcome = (
                "The audio is kept: Retranscribe... in History runs it in "
                "another language."
            )
        if not self._shutdown_started:
            self.busy_overlay_error.emit(
                f"The retry ran in {ran} because {recorded} is not offered by the "
                f"current engine and model. {outcome}"
            )

    def _keep_audio_with_transcript(
        self,
        wav_bytes: bytes,
        *,
        recording_id: str,
        recorded_at: datetime,
        language_mode: str = "",
        archive: bool = True,
    ) -> str:
        """Where this recording's audio now lives, "" when it could not be kept.

        Saved as an unfinished recording and normally moved to the recordings
        folder as a kept copy (`kept_...`), which "Keep Recordings" never
        deletes. During Quit, link the file in the unfinished store directly
        because a configured archive may stall on an unavailable filesystem. The
        file's language tag is `language_mode`, else the language the
        recording was made in. A move that fails leaves the file in the
        unfinished recordings folder and answers that path (logged): History
        links it there. The same applies when Import reserved the file or
        History already links it. Only a successful move retires the original
        from `_secured_recordings`; any later release checks History too.

        Never raises, whatever the store or the folder does: it runs inside the
        delivery of a finished transcript, before its History entry is written,
        and an exception out of it would discard that transcript."""
        store = self._unfinished_recording_store
        try:
            # The copy written when the slot moved on
            # (`_secure_recordings_without_transcript`) is taken over: it is
            # this audio already, and taking it needs no write.
            recording = store.find(recording_id)
            try:
                verified = recording is not None and recording_audio_matches(
                    recording.path, BytesIO(wav_bytes)
                )
            except OSError:
                verified = False
            if not verified:
                saved = store.save(
                    wav_bytes,
                    recording_id=recording_id,
                    recorded_at=recorded_at,
                    language_mode=(
                        language_mode
                        or self._recorded_language_by_recording_id.get(recording_id, "")
                    ),
                    verify_existing=True,
                )
                recording = next(
                    (
                        item
                        for item in store.find_all(recording_id, include_suffixed=True)
                        if item.path == saved
                    ),
                    None,
                )
        except Exception:
            self._logger.exception(
                "Failed to keep the audio of a transcript. recording_id=%s",
                recording_id,
            )
            return ""
        if recording is None:
            self._logger.warning(
                "The saved audio of a transcript could not be found again, so "
                "it is not linked and may sit in the unfinished recordings "
                "folder. recording_id=%s",
                recording_id,
            )
            return ""
        if not archive:
            return os.path.abspath(recording.path)
        try:
            with self._history_store.change_recovery_audio(recording.path):
                kept = store.move_to(
                    recording,
                    Path(self._resolve_recordings_dir()),
                    as_kept_copy=True,
                )
        except FileNotFoundError:
            if not recording.path.is_file():
                replacement = self._write_unfinished_recording(
                    wav_bytes,
                    recording_id,
                    recorded_at,
                    recording.language_mode,
                    verify_existing=True,
                )
                return os.path.abspath(replacement) if replacement else ""
            self._logger.exception(
                "Failed to move kept audio. recording_id=%s", recording_id
            )
        except OSError as exc:
            self._logger.info(
                "recording_copy_kept path=%s reason=%s", recording.path, exc
            )
        except Exception:
            self._logger.exception(
                "Failed to move the audio of a transcript to the recordings "
                "folder. recording_id=%s",
                recording_id,
            )
        else:
            self._secured_recordings.pop(recording_id, None)
            return os.path.abspath(kept)
        return os.path.abspath(recording.path)

    def _mark_last_recording_transcribing(
        self, job: _TranscriptionJob, settings: AppSettings
    ) -> None:
        """Mark the job's own recording transcribing, keyed like every other
        mark. Unkeyed, a retry of an older failure relabelled the newest
        recording's slot -- the one its stop had just marked canceled -- as
        transcribing (the wave-14 concurrency lens)."""
        if not job.marks_last_recording:
            return
        try:
            self._last_recording_store.mark_transcribing(
                engine=settings.engine,
                model=self._selected_model_name(settings),
                mode=settings.mode,
                expected_recording_id=job.source_recording_id or None,
            )
        except Exception:
            self._logger.exception("Failed to mark last recording as transcribing")

    def _mark_last_recording_failed(
        self,
        job: _TranscriptionJob | None,
        error_text: str,
        *,
        session_recording_id: str = "",
    ) -> bool:
        """Guarded like the completion mark: an older job failing after a
        newer recording was stored must not relabel that recording. No
        job is the live stream's own session, keyed by the id its persist
        handed back ("" for a store answering none keeps the unconditional
        write).

        True when the store took the mark. False when the job marks nothing,
        when the slot holds another recording than the job's, or when the
        write failed: the recording is then not kept by this mark.
        """
        if job is not None and not job.marks_last_recording:
            return False
        expected = job.source_recording_id if job is not None else session_recording_id
        try:
            return bool(
                self._last_recording_store.mark_failed(
                    error_text,
                    expected_recording_id=expected or None,
                )
            )
        except Exception:
            self._logger.exception("Failed to persist last recording failure state")
            return False

    def _promote_request_audio_for_retry(
        self, request_token: int, job: _TranscriptionJob | None
    ) -> bool:
        payload = self._request_audio_by_token.pop(request_token, None)
        if payload is None:
            return False
        wav_bytes, _settings = payload
        # The identity a retry of these bytes carries: the failed job's own
        # recording, recorded when it was registered -- never the store's
        # slot at retry time, which a newer recording may hold by then.
        self._hold_failed_audio_for_retry(
            wav_bytes, job.source_recording_id if job is not None else ""
        )
        return True

    def _hold_failed_audio_for_retry(self, wav_bytes: bytes, recording_id: str) -> None:
        """Make these bytes the Retry slot and keep the failure it replaces.

        Every writer of the slot comes through here. A failure used to
        replace the slot outright, so a queued dictation failing while another
        failure waited for Retry (or while its retry ran) took that one's only
        copy from memory. The replaced failure now waits behind the slot, up
        to `RETRY_OLDER_FAILURES_MAX`, and comes forward when the slot's own
        recording is resolved. The same failure promoted again (a failed
        retry) is the slot already and is not stacked.
        """
        held = (bytes(wav_bytes), recording_id)
        replaced = (self._last_failed_wav_bytes, self._last_failed_recording_id)
        older = [entry for entry in self._older_failed_audio if entry != held]
        if replaced[0] and replaced != held:
            older.append(replaced)
        unsaved = []
        while len(older) > RETRY_OLDER_FAILURES_MAX:
            dropped = older.pop(0)
            kept_at = self._keep_dropped_failure(*dropped)
            if not kept_at:
                # Not written: dropping it from memory would lose it, so it
                # stays held past the limit, and the tray says why.
                unsaved.append(dropped)
            self._logger.warning(
                "retry_failure_dropped bytes=%d recording_id=%s kept=%s: more "
                "than %d failed recordings are waiting for Retry",
                len(dropped[0]),
                dropped[1] or "n/a",
                kept_at or "no, held in memory",
                RETRY_OLDER_FAILURES_MAX + 1,
            )
        if unsaved:
            self.busy_overlay_error.emit(
                f"{len(unsaved)} failed recording(s) could not be saved to "
                f"{self._unfinished_recording_store.directory} (see the log). "
                "They stay in memory for Retry; a crash before then loses them."
            )
        with self._audio_files_in_use_lock:
            self._older_failed_audio = unsaved + older
            self._last_failed_wav_bytes, self._last_failed_recording_id = held

    def _keep_dropped_failure(self, wav_bytes: bytes, recording_id: str) -> str:
        """A failure pushed out of the in-memory Retry list goes to the
        unfinished store instead of being lost (D4 of 2026-11-24); the next
        start offers it. Taken out of `_secured_recordings`, so no later
        delivery or cancel deletes it: nothing in this session leads to it
        any more. Where it is now, "" when the write failed."""
        identity = recording_id or uuid4().hex
        path = (
            self._secured_recordings.pop(recording_id, None) if recording_id else None
        )
        if path is None or not path.exists():
            path = self._write_unfinished_recording(
                wav_bytes,
                identity,
                self._recorded_at_by_recording_id.get(recording_id) or datetime.now(),  # noqa: DTZ005 (local wall clock, as the file names are)
                self._recorded_language_by_recording_id.get(recording_id, ""),
            )
        return str(path) if path is not None else ""

    def _drop_request_audio(self, request_token: int) -> None:
        self._request_audio_by_token.pop(request_token, None)

    def _retire_retry_audio_delivered_by(
        self, request_token: int, job: _TranscriptionJob | None
    ) -> None:
        """Drop a delivered job's request audio, and retire the retry slot
        only when that audio is the slot's own: the same bytes under the
        same recording id.

        The slot -- `_last_failed_wav_bytes` beside
        `_last_failed_recording_id` -- holds the most recent failure kept
        for Retry, and every foreground success used to empty it. A queued
        dictation that fails while the next one is already recorded is
        promoted there and reported with "The audio was kept -- use Retry
        to try again"; the next one's success then discarded those bytes,
        their only copy, because the store keeps one managed file and the
        newer recording's save had already replaced the older one's
        (measured on the real store; the wave-15 concurrency lens). A
        success retires the failure it resolves -- the retry of the slot's
        own bytes -- and any other recording's success leaves the slot
        alone.

        Its own is the id as well: the retry carries the slot's id (""
        included, for bytes the store never received), and bytes alone
        stood in for it, so byte-identical audio from a different
        recording retired the slot (the wave-16 reach and concurrency
        lenses). What the id cannot separate is two recordings the store
        never received carrying the same bytes: "" beside "".
        """
        payload = self._request_audio_by_token.pop(request_token, None)
        if payload is None:
            return
        wav_bytes, _settings = payload
        delivered_id = job.source_recording_id if job is not None else ""
        self._retire_delivered_failure(wav_bytes, delivered_id)

    @QtCore.Slot()
    def _retire_imported_failures(self) -> None:
        # Worker signals need not reach Qt before Quit or the next capture.
        # Only the GUI thread mutates the current and older Retry slots.
        with self._audio_files_in_use_lock:
            resolved, self._resolved_imports = self._resolved_imports, []
        for result in resolved:
            snapshot = result.snapshot
            changed = self._retire_delivered_failure(
                snapshot.audio_bytes, snapshot.recording_id
            )
            if changed and not self._shutdown_started:
                self._overlay.retire_retry_offer()
            if result.release_copy:
                # A newer capture can secure this WAV during the provider
                # call. Inspect the current GUI-owned registry after Import
                # has released the file reservation, never a stale path.
                self._release_secured_recording(
                    snapshot.recording_id,
                    still_needed_for_retry=self._recording_still_pending(
                        snapshot.recording_id, excluding=-1
                    ),
                    resolved=result,
                )

    def _retire_delivered_failure(self, wav_bytes: bytes, recording_id: str) -> bool:
        """Remove only these bytes under this ID. Return whether Retry changed."""
        with self._audio_files_in_use_lock:
            return self._remove_failure_locked((wav_bytes, recording_id))

    def _remove_failure_locked(self, delivered: tuple[bytes, str]) -> bool:
        # A failure waiting behind the slot is resolved the same way: this
        # delivery is its retry.
        self._older_failed_audio = [
            entry for entry in self._older_failed_audio if entry != delivered
        ]
        if delivered != (self._last_failed_wav_bytes, self._last_failed_recording_id):
            return False
        if not self._last_failed_wav_bytes:
            return False
        # The newest of the failures behind it comes forward.
        (self._last_failed_wav_bytes, self._last_failed_recording_id) = (
            self._older_failed_audio.pop() if self._older_failed_audio else (b"", "")
        )
        return True

    # -- Transcription queue --------------------------------------------------

    def _new_recording_active(self) -> bool:
        """Whether a newer recording owns the live session.

        A pending streaming finalize keeps ``_streaming_recording`` True until
        its result is handled, so that flag must not count here; only an active
        capture or an in-progress recording start marks a queued job background.
        """
        return self._audio_capture is not None or self._recording_start_in_progress

    def _is_foreground_transcription(
        self,
        request_token: int | None,
        job: _TranscriptionJob | None = None,
    ) -> bool:
        """Whether a worker result/progress belongs to the live overlay session."""
        if request_token is None:
            return True
        if job is None:
            job = self._jobs.get(request_token)
        if (
            job is None
            and self._active_request_token is None
            and not self._new_recording_active()
        ):
            return True
        # A job a newer recording demoted to history-only stays that way even
        # when the newer recording submits nothing -- silence-gated, no audio,
        # cancelled -- and so never retargets the active token: pasting it
        # then is exactly what the user's `history` mode declined.
        return (
            self._active_request_token == request_token
            and not self._new_recording_active()
            and not (job is not None and job.aborting)
            and not (
                job is not None
                and job.background_delivery == CONCURRENT_TRANSCRIPTION_MODE_HISTORY
            )
        )

    def _register_transcription_job(
        self,
        request_token: int,
        settings: AppSettings,
        mode: str,
        *,
        source_audio_path: str = "",
        source_recording_id: str | None = None,
        language_fallback_from: str = "",
        is_retry: bool = False,
    ) -> _TranscriptionJob:
        """Track a submitted transcription for the queue and target insertion.

        The current target window/signature are snapshotted now so the result
        can later be inserted into the window that was focused for this
        recording, even after a newer recording reused the shared target state.

        Every road names the job's recording: the recording roads pass the
        id their persist handed back, "" when that write did not happen
        (the slot is then the previous recording's), and a retry the id of
        the recording whose bytes it resubmits. `None` resolves the store's
        slot -- no production road passes it since wave 18 -- and a slot
        that cannot be named, a read that raised or a state without an id,
        resolves to "". A job with "" marks nothing on any road: the mark
        an empty id would key is unconditional, and it relabelled or
        deleted whatever the slot held when the job ended (the wave-18
        reach lens, on the real store).
        """
        if source_recording_id is None:
            source_recording_id = self._current_last_recording_id()
        marks_last_recording = bool(source_recording_id)
        if is_retry:
            # Retry targets the window where it was requested. The shared
            # recording target may belong to an unrelated job in flight.
            target_handle, target_signature = self._current_insert_target()
        else:
            target_handle = self._target_window_handle
            target_signature = self._target_focus_signature
        job = _TranscriptionJob(
            token=request_token,
            engine=settings.engine,
            model=self._selected_model_name(settings),
            mode=mode,
            settings=replace(settings),
            target_handle=target_handle,
            target_signature=target_signature,
            recorded_after_paste=(
                self._paste_serial
                if is_retry or self._recording_started_after_paste is None
                else self._recording_started_after_paste
            ),
            source_recording_id=source_recording_id,
            credentials_generation=self._credentials_generation,
            language_fallback_from=language_fallback_from,
            is_retry=is_retry,
            marks_last_recording=marks_last_recording,
            source_audio_path=str(source_audio_path or "").strip(),
            transcript_revision_at_submission=self._transcript_delivery_revision,
        )
        self._jobs[request_token] = job
        if source_recording_id:
            self._recorded_at_by_recording_id[source_recording_id] = job.created_at
        self._update_queue_overlay()
        return job

    def _finish_transcription_job(self, request_token: int | None) -> None:
        if request_token is None:
            return
        self._remove_deferred_background_result(request_token)
        job = self._jobs.pop(request_token, None)
        if job is not None:
            if job.retry_reservation is not None:
                job.retry_reservation.close()
            self._save_stashed_streaming_partial(job)
            job.insertion_deferred = False
            self._update_queue_overlay()
        if request_token == self._stream_kept_finalize_token:
            self._stream_kept_finalize_token = None
            self._release_stream_held_repaste()

    def _save_stashed_streaming_partial(self, job: _TranscriptionJob) -> None:
        """Keep a streaming dictation whose finalize produced nothing.

        Every path that delivers real text clears the stash first, so
        reaching this with one still set means the transcript exists
        nowhere else: pressing Cancel while the overlay says
        "Finalizing streaming transcript..." aborts the stream instead of
        stopping it, so the provider never returns the text either, and
        the session state that held it was cleared to unblock the next
        recording. A finished transcription is never discarded, and
        neither is a cancelled one's partial.
        """
        # The normal caller has popped the job. Quit closes the result handoff
        # before saving any remaining stashes and clears all jobs afterwards.
        partial = (job.stashed_partial or "").strip()
        if not partial:
            return
        if not job.audio_copied:
            # The managed recording is replaceable, and a canceled finalize
            # does not populate Retry. Use the recovery store so neither
            # Cancel nor Quit needs to open the archive to preserve the WAV.
            self._keep_audio_of_a_delivery(job, archive=False)
            if not job.audio_copied and job.token in self._request_audio_by_token:
                error = "The audio of an incomplete transcription could not be copied."
                if not self._mark_last_recording_failed(job, error):
                    self._promote_request_audio_for_retry(job.token, job)
        self._logger.info(
            "streaming_partial_rescued token=%s chars=%d",
            job.token,
            len(partial),
        )
        entry = self._append_transcript_history(
            partial,
            job.settings,
            "streaming",
            source_recording_id=job.source_recording_id,
            source_audio_path=job.source_audio_path,
        )
        # A canceled finalize can finish winding down after another recording
        # becomes active or even delivers its result. Its partial then belongs
        # in History alone, so Copy, Edit and re-paste keep their current text.
        if (
            not self._shutdown_started
            and not self._overlay_session_active()
            and job.transcript_revision_at_submission
            == self._transcript_delivery_revision
        ):
            self._set_last_transcript(
                partial,
                entry,
                created_at=job.created_at,
                is_rescued_stream_partial=True,
            )
        elif entry is None and not self._shutdown_started:
            self._offer_unsaved_background_copy(job, partial)

    @staticmethod
    def _queue_job_label(
        job: _TranscriptionJob,
        *,
        rank: int,
        total: int,
    ) -> str:
        engine = (job.engine or "").strip() or "transcriber"
        model = (job.model or "").strip()
        rank_label = f"#{rank}/{total}" if total > 1 else "#1"
        if total > 1 and rank == 1:
            rank_label = f"{rank_label} Oldest"
        elif total > 1 and rank == total:
            rank_label = f"{rank_label} Newest"
        timestamp = job.created_at.strftime("%H:%M:%S")
        provider = f"{engine} · {model}" if model else engine
        # Before the provider and model: the overlay row is one elided line,
        # and with real model names a status at the end was cut off -- the one
        # word that tells a finished result waiting to be pasted from a
        # running transcription.
        status = "Pending insert · " if job.insertion_deferred else ""
        # The language the recording was made in (the job's own snapshot, not
        # the one selected now), a short code right after the time so the
        # elided row keeps it; the full name is not needed to tell two apart.
        language_mode = job.settings.language_mode
        language = (
            "Auto" if language_mode == DEFAULT_LANGUAGE_MODE else language_mode.upper()
        )
        return f"{rank_label} · {status}{timestamp} · {language} · {provider}"

    @staticmethod
    def _undelivered_row_label(entry: _UndeliveredInsert) -> str:
        """One queue row for a transcript that did not reach its window.

        Sent as `QUEUE_ROW_KIND_UNDELIVERED`, so the overlay gives the row a
        Dismiss button and its own colour; that button emits the same
        `queue_cancel_requested`, which `cancel_queued_transcription` answers
        by dismissing the row.
        """
        preview = " ".join(entry.text.split())
        if len(preview) > _UNDELIVERED_PREVIEW_CHARS:
            preview = preview[: _UNDELIVERED_PREVIEW_CHARS - 3].rstrip() + "..."
        if entry.may_have_pasted:
            status = "Possibly inserted, check the window"
        elif entry.outside_text_field:
            status = "Not in a text field"
        elif entry.from_earlier_session:
            status = "From earlier session"
        else:
            status = "Not inserted"
        timestamp = entry.created_at.strftime("%H:%M:%S")
        return f'{status} · {timestamp} · "{preview}"'

    def _update_queue_overlay(self) -> None:
        setter = getattr(self._overlay, "set_transcription_queue", None)
        if not callable(setter):
            return
        # A result the pace alone holds is pasted within the restore delay;
        # listed, it flashed the panel open and shut under a "Transcribing"
        # title for a paste the overlay already showed as Done.
        visible_jobs = [
            job for job in self._jobs.values() if not job.aborting and not job.pace_held
        ]
        total = len(visible_jobs)
        items = [
            (
                job.token,
                self._queue_job_label(job, rank=index, total=total),
                QUEUE_ROW_KIND_TRANSCRIPTION,
            )
            for index, job in enumerate(visible_jobs, start=1)
        ]
        items.extend(
            (
                entry.row_id,
                self._undelivered_row_label(entry),
                QUEUE_ROW_KIND_UNDELIVERED,
            )
            for entry in self._undelivered_inserts
        )
        setter(items)
        self._update_not_inserted_badge()

    def _update_not_inserted_badge(self) -> None:
        """Count what waits to be inserted on the overlay's amber badge.

        Owner's request 2026-10-09: with a long queue several pastes can
        fail, and the Insert offer of one of them is painted over by the
        next recording's Listening. The badge counts every insertable row --
        failed, "not in a text field", from the startup notice -- and names
        the re-paste hotkey while it is registered (the tray menu
        otherwise). A "possibly inserted" row is not counted: nothing pastes
        it again. It lives in the queue panel, which no state change
        touches, so it stays through the next recording.
        """
        setter = getattr(self._overlay, "set_not_inserted_badge", None)
        if not callable(setter):
            return
        insertable = self._insertable_undelivered()
        count = len(insertable)
        if not count:
            setter("", "")
            return
        how = self._registered_repaste_hotkey() or "tray menu"
        noun, them = (
            ("transcript was", "it") if count == 1 else ("transcripts were", "them")
        )
        history = (
            " Every transcript is in History."
            if all(row.saved_in_history for row in insertable)
            else ""
        )
        setter(
            f"{count} not inserted · {how}",
            f"{count} {noun} not inserted: {self._repaste_how()} to insert "
            f"{them} at the caret, or Dismiss a row.{history}",
        )

    # -- Transcripts that did not reach their window --------------------------

    def _record_undelivered_insert(
        self,
        text: str,
        *,
        may_have_pasted: bool,
        created_at: datetime,
        history_entry: TranscriptHistoryEntry | None,
        outside_text_field: bool = False,
        doubt_serial: int = 0,
        from_earlier_session: bool = False,
        parts: Sequence[tuple[TranscriptHistoryEntry | None, str]] = (),
        stream_append: _StreamAppend | None = None,
        fallback_result: _RepasteResult | None = None,
        included_results: frozenset[_RepasteResult] = frozenset(),
    ) -> _UndeliveredInsert | None:
        """Keep a failed or doubtful paste listed until inserted or dismissed.

        ``parts`` are the results a coalesced paste joined, each with its
        entry; without them the text is one part with ``history_entry``.
        """
        transcript = text if stream_append else text.strip()
        if not transcript.strip() or self._shutdown_started:
            return None
        self._undelivered_row_counter += 1
        entry = _UndeliveredInsert(
            row_id=-self._undelivered_row_counter,
            text=transcript,
            may_have_pasted=may_have_pasted,
            created_at=created_at,
            outside_text_field=outside_text_field,
            doubt_serial=doubt_serial,
            from_earlier_session=from_earlier_session,
            parts=tuple(parts) or ((history_entry, transcript),),
            stream_append=stream_append,
            fallback_result=fallback_result,
            included_results=included_results,
        )
        self._undelivered_inserts.append(entry)
        # F10 can be refused just before its previous paste's receipt arrives.
        # The resulting row and whole Insert offer are one recovery action.
        backs_offer = (
            fallback_result is not None
            and fallback_result is self._insert_action_fallback_result
            and not (self._insert_action_rows or self._insert_offer_may_have_pasted)
            and not may_have_pasted
            and self._insert_action_append is None
            and stream_append is None
        )
        # A late receipt may change an already requested whole F10 into
        # recovery. Bind now so dismissal before the timer fires wins too.
        held = self._pending_repaste
        if backs_offer:
            offer_changed = transcript != self._insert_action_text
            self._insert_action_text = transcript
            self._insert_action_entry = entry.history_entry
            self._insert_action_rows = (entry,)
            self._insert_action_fallback_result = None
            if (
                held is not None
                and held.rowless_offer_revision == self._insert_offer_revision
            ):
                self._pending_repaste = replace(held, offer_rows=(entry,))
            # A History edit can have reached the receipt's parts while the
            # whole offer still showed the earlier text. Refresh that offer
            # only if its Insert button still owns the screen.
            if (
                offer_changed
                and self._overlay.state == "Error"
                and self._overlay.detail == self._insert_button_detail
                and not self._overlay_session_active()
            ):
                if self._underlying_offer_error is None:
                    self._paint_after_edit("followed")
                else:
                    self._paint_status_keeping_offer(
                        "Error", self._underlying_offer_error
                    )
        if (
            held is not None
            and held.rowless_offer_revision is None
            and not (held.undelivered or held.offer_rows)
        ):
            if fallback_result is not None:
                same_result = held.fallback_result is fallback_result
            else:
                same_result = (
                    held.whole_entry is not None and held.whole_entry == history_entry
                ) or (
                    held.whole_delivery is not None
                    and stream_append is not None
                    and stream_append.delivery is held.whole_delivery
                )
            if same_result:
                self._pending_repaste = replace(
                    held, undelivered=(entry,), whole_entry=None, whole_delivery=None
                )
        self._logger.info(
            "undelivered_insert_recorded row=%d may_have_pasted=%s "
            "outside_text_field=%s from_earlier_session=%s chars=%d waiting=%d",
            -self._undelivered_row_counter,
            may_have_pasted,
            outside_text_field,
            from_earlier_session,
            len(transcript),
            len(self._insertable_undelivered()),
        )
        self._update_queue_overlay()
        return entry

    def _insertable_undelivered(self) -> list[_UndeliveredInsert]:
        """The waiting transcripts the re-paste may paste: never one whose
        keystroke already went out."""
        return [
            entry for entry in self._undelivered_inserts if not entry.may_have_pasted
        ]

    def _repaste_rows(self) -> list[_UndeliveredInsert]:
        """The rows the re-paste hotkey pastes: the failed ones, joined.

        A "not in a text field" row only when no failed row waits. Its
        verdict can be wrong -- the text may be in the document -- so joining
        it to a failed paste pasted a text that had landed a second time (the
        2026-10-03 review). Several can wait, each a queued result pasted
        before the next dictation: the paste of a later dictation drops
        those already saved in History (`_drop_superseded_doubtful_rows`).
        """
        insertable = self._insertable_undelivered()
        failed = [entry for entry in insertable if not entry.outside_text_field]
        candidates = failed or insertable
        # A live ending belongs at the current caret immediately after its
        # prefix. Joining another result on either side loses that boundary
        # and prevents a subsequent edit from identifying the missing words.
        for row in reversed(candidates):
            if row.stream_append is not None:
                return [row]
        # A late unread verdict for an earlier result can arrive after
        # a later refusal. Preserve capture order, not notification order.
        return sorted(candidates, key=lambda row: row.created_at.timestamp())

    def _note_paste_went_out(
        self,
        keep_rows: Sequence[_UndeliveredInsert],
        recorded_after_paste: int | None,
    ) -> None:
        """Count a paste whose keystroke went out; retire what it supersedes.

        ``recorded_after_paste`` is the pasted dictation's
        `_TranscriptionJob.recorded_after_paste`, the newest one's for a
        joined paste. None is a paste made now -- a re-paste, an Insert,
        live streaming text -- which is later than every listed row.
        """
        dictated = (
            self._paste_serial if recorded_after_paste is None else recorded_after_paste
        )
        self._paste_serial += 1
        self._newest_pasted_dictation = max(self._newest_pasted_dictation, dictated)
        self._drop_superseded_doubtful_rows(keep_rows, dictated)

    def _drop_superseded_doubtful_rows(
        self, keep: Sequence[_UndeliveredInsert], dictated: int
    ) -> None:
        """A paste went out: older doubtful rows saved in History go.

        ``dictated`` says how many pastes had gone out when the pasted
        dictation was recorded. A row whose doubtful paste came after that
        stays: the result was already recorded when the doubt was reported,
        so its paste says nothing about whether the user saw the report.
        Dropped by every paste, a doubtful row vanished as soon as the next
        queued result went out, usually within a second (the owner,
        2026-11-24: "the not-inserted notice vanished when several results
        were queued").

        Whether such a paste missed cannot be settled later, and a window
        whose prompt always reads as no text field (a review probe got that
        on an Electron window 20 times of 20) would otherwise collect one row
        per dictation. The user saw the report when it was made. Only retire
        rows whose entire text stays in History. A later "text field" verdict
        in the same window is no proof the earlier element was one -- clicking
        into the field after pasting onto a button is the case the report exists for -- so
        the rule is "superseded by the next dictation", not "disproved".

        A row a paced re-paste names stays: the user pressed F10 or Insert
        for it, and the queued paste the pace let go first dropped it, so the
        re-paste found nothing to paste (the 2026-10-03 second review). So
        does a row the paste in progress is built from (``keep``): when that
        paste's keystroke went out and its cleanup failed, the re-paste marks
        the row "possibly inserted" afterwards, and it must still be listed.
        """
        self._apply_history_trims()
        pending = self._pending_repaste
        requested = (
            (*pending.undelivered, *pending.offer_rows, *keep)
            if pending is not None
            else tuple(keep)
        )
        superseded = [
            entry
            for entry in self._undelivered_inserts
            if entry.outside_text_field
            and entry.saved_in_history
            and dictated >= entry.doubt_serial
            and not any(entry is named for named in requested)
        ]
        if not superseded:
            return
        self._retire_undelivered(superseded)
        self._remove_insert_offer_rows(superseded)
        self._logger.info("undelivered_insert_superseded rows=%d", len(superseded))

    def _still_insertable(
        self, rows: Sequence[_UndeliveredInsert]
    ) -> tuple[_UndeliveredInsert, ...]:
        """Those of `rows` still listed and insertable, by identity."""
        insertable = self._insertable_undelivered()
        return tuple(row for row in rows if any(row is entry for entry in insertable))

    def _retire_undelivered(
        self, entries: Sequence[_UndeliveredInsert], *, retire_receipts: bool = False
    ) -> None:
        """Drop exactly the given rows.

        By identity, never by text: two dictations of "okay." are two rows,
        and the overlay's Insert on one of them retired both (the 2026-10-01
        review). A successful retry only retires insertable rows. Dismiss
        can also retire a "possibly inserted" row.

        Dismissal and a successful retry also retire the old read receipts
        for those rows. A superseding paste that sent other text keeps the
        receipts: an unread verdict can still recover that older paste.
        """
        delivered = {id(entry) for entry in entries}
        before = len(self._undelivered_inserts)
        self._undelivered_inserts = [
            entry for entry in self._undelivered_inserts if id(entry) not in delivered
        ]
        if len(self._undelivered_inserts) != before:
            self._update_queue_overlay()
        if retire_receipts and delivered:
            for key, check in list(self._paste_checks.items()):
                if id(check.doubtful_row) in delivered:
                    del self._paste_checks[key]

    def _dismiss_undelivered(self, row_id: int | None = None) -> bool:
        """Dismiss one listed row, or every row when ``row_id`` is None."""
        removed = [
            row
            for row in self._undelivered_inserts
            if row_id is None or row.row_id == row_id
        ]
        if not removed:
            return False
        self._retire_undelivered(removed, retire_receipts=True)
        self._remove_insert_offer_rows(removed)
        self._logger.info("undelivered_insert_dismissed rows=%d", len(removed))
        return True

    def _remove_insert_offer_rows(self, removed: Sequence[_UndeliveredInsert]) -> None:
        """Keep the pending offer and its button aligned with the queue."""
        remaining = tuple(
            row
            for row in self._insert_action_rows
            if not any(row is gone for gone in removed)
        )
        if len(remaining) == len(self._insert_action_rows):
            return
        visible = (
            self._overlay.state == "Error"
            and self._insert_button_detail is not None
            and self._overlay.detail == self._insert_button_detail
        )
        failure = self._underlying_offer_error
        if remaining:
            self._insert_action_rows = remaining
            self._insert_action_text = _join_transcripts(
                [row.text for row in remaining]
            )
            single = remaining[0] if len(remaining) == 1 else None
            self._insert_action_entry = single.history_entry if single else None
            self._insert_action_append = single.stream_append if single else None
        else:
            self._retire_insert_offer()
        if visible:
            if failure is not None:
                self._paint_status_keeping_offer("Error", failure)
            else:
                self._paint_status_keeping_offer("Idle", "")

    def _registered_repaste_hotkey(self) -> str:
        """The re-paste hotkey's label while it is registered, else "".

        Named only while registered: a combination another program holds
        does nothing when pressed.
        """
        hotkey = str(getattr(self._settings, "repaste_hotkey", "") or "").strip()
        return hotkey if hotkey and self._repaste_hotkey_registration_ok else ""

    def _repaste_how(self) -> str:
        """How the user inserts waiting transcripts, as a phrase."""
        how = f'choose "{TRAY_REPASTE_ACTION_LABEL}" in the tray menu'
        hotkey = self._registered_repaste_hotkey()
        return f"press {hotkey} or {how}" if hotkey else how

    def _undelivered_hint(self) -> str:
        """How many transcripts wait, and how to insert them; "" for none."""
        rows = self._repaste_rows()
        if rows and rows[0].stream_append is not None:
            return (
                f"To insert the missing ending, click after its live text and "
                f"{self._repaste_how()}. Other results stay separate."
            )
        count = len(rows)
        if not count:
            return ""
        noun = "transcript is" if count == 1 else "transcripts are"
        them = "it" if count == 1 else "them"
        return (
            f"{count} {noun} waiting to be inserted: {self._repaste_how()} "
            f"to insert {them}."
        )

    def _mark_job_recording_canceled(
        self, job: _TranscriptionJob, *, foreground: bool
    ) -> None:
        """Record a job's cancel in the last-recording store, on every road.

        The cancel hotkey marked the recording canceled and the queue row's X
        did not: the job it stops is background from then on, and a
        background failure marks nothing, so the store kept "transcribing"
        for a job that had ended while the hotkey road wrote "canceled" (the
        wave-13 reach lens; the two roads differed in the state file alone,
        the recovery prompt reads the status only for "failed"). Keyed by the
        job's own recording id like the completion and failure marks, so the
        X on an older row never relabels the newest recording; a job whose id
        is unknown is marked only while it is the foreground one, which is
        what the hotkey always did. A job transcribing bytes the store never
        received marks nothing (`marks_last_recording`).
        """
        if not job.marks_last_recording:
            return
        expected = job.source_recording_id or None
        if expected is None and not foreground:
            return
        try:
            self._last_recording_store.mark_canceled(
                "Transcription canceled by user.",
                expected_recording_id=expected,
            )
        except Exception:
            self._logger.exception("Failed to mark canceled transcription")

    def _request_job_stop(self, request_token: int | None, *, delivery: str) -> None:
        """Request a real stop of an in-flight transcription.

        Sets the job's abort flag so a cooperative transcriber stops its compute
        and a not-yet-started worker skips it. The job stays registered until the
        worker resolves it: a result that still arrives is delivered per
        ``delivery`` (history-only here), and a worker that actually aborts emits
        ``transcription_canceled``. A future canceled before it starts is removed
        immediately.
        """
        if request_token is None:
            return
        job = self._jobs.get(request_token)
        if job is None:
            return
        # Read before the abort flag: a job is foreground while its token is
        # the live one and no newer recording has started.
        foreground = (
            request_token == self._active_request_token
            and not self._new_recording_active()
        )
        job.aborting = True
        cancellation = job.stream_audio_cancellation
        if cancellation is not None:
            cancellation.cancel()
        job.background_delivery = delivery
        if job.insertion_deferred:
            # A finished transcript waiting to be pasted: its recording
            # completed, and a cancel mark would make that audio recoverable.
            self._remove_deferred_background_result(request_token)
            job.insertion_deferred = False
            self._finish_transcription_job(request_token)
            return
        if self._stream_failure_on_cancel(job) is not None:
            job.keep_audio_after_cancel = True
        ends_current_stream = (
            request_token == self._active_request_token
            and job.mode == "streaming"
            and self._streaming_recording
        )
        if ends_current_stream:
            self._stream_abort_requested = True
        self._mark_job_recording_canceled(job, foreground=foreground)
        if ends_current_stream:
            # This job is the pending streaming finalize; stopping it ends the
            # streaming session. Clear the session state so the next recording
            # is not blocked waiting on a finalize that now resolves
            # history-only in the background. Take the live transcript with
            # it: the reset below is what used to destroy the only in-app
            # copy, and the aborted stream returns none of its own.
            job.seal_stream_partial(
                self._retire_published_stream_partial(),
                self._current_streaming_partial_text(),
            )
            self._active_stream_settings = None
            self._reset_streaming_state()
        if self._active_request_token == request_token:
            self._active_request_token = None
            self._last_transcribe_settings = None
        canceled_before_start = False
        future = job.future
        if future is not None:
            try:
                canceled_before_start = bool(future.cancel())
            except Exception:
                canceled_before_start = False
        if canceled_before_start:
            self._release_stream_job_runtime(job, abort=True)
            failure_text = self._stream_failure_on_cancel(job)
            if failure_text is None:
                self._finish_canceled_transcription(request_token)
                return
            self._on_transcription_failed(
                failure_text,
                request_token=request_token,
                flush_deferred=False,
            )
        else:
            # Hide the aborting row while the worker winds down.
            self._update_queue_overlay()

    def _remove_deferred_background_result(self, request_token: int) -> None:
        self._deferred_background_results = [
            (job, text)
            for job, text in self._deferred_background_results
            if job.token != request_token
        ]

    def cancel_queued_transcription(self, request_token: int) -> None:
        """Cancel a single queued/running transcription from the overlay.

        The compute is stopped where supported; a transcript that still finishes
        is kept in history rather than discarded. On a "Not inserted" row the
        same button dismisses the row; its transcript stays in history.
        """
        if self._dismiss_undelivered(request_token):
            return
        job = self._jobs.get(request_token)
        if job is None:
            return
        if job.pace_held:
            # Not listed, so only a row the panel showed a moment earlier
            # can ask; the overlay already shows this paste as Done.
            self._logger.info("queue_cancel_ignored_pace_held token=%d", request_token)
            return
        was_active = request_token == self._active_request_token
        canceled_text = self._canceled_text(job)
        self._request_job_stop(
            request_token,
            delivery=CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
        )
        # Canceling a queued/foreground transcription is an explicit user action:
        # deliver every completed deferred insert now — even if another
        # transcription is still running — instead of leaving earlier finished
        # transcripts stuck pending. The flush still no-ops while a recording is
        # active (never insert mid-recording).
        reported_failure = self._flush_deferred_background_results(
            ignore_active_transcription=True
        )
        if was_active and not self._new_recording_active() and not reported_failure:
            # The foreground transcription was canceled; reflect it in the
            # main overlay area instead of leaving a stale "Processing".
            # Unless the flush above just reported a transcript that could not
            # be pasted: that Error carries the text and the Insert action, and
            # this line would replace both with three words.
            self._paint_status_keeping_offer("Done", canceled_text)

    @staticmethod
    def _canceled_text(job: _TranscriptionJob | None) -> str:
        """What the overlay says after the job it showed was canceled. A retry
        says so: the dictation behind it may still be transcribing, and
        "Transcription canceled." read as if that one had stopped."""
        if job is not None and job.is_retry:
            return "Retry canceled."
        return "Transcription canceled."

    def clear_transcription_queue(self) -> None:
        """Cancel every queued/running transcription.

        Every job is stopped before anything is delivered, which is what makes
        this different from cancelling the rows one at a time.
        `cancel_queued_transcription` flushes the deferred inserts on purpose,
        so that the X on one row does not strand the finished transcripts on
        the rows beside it -- but on the first iteration of a loop over every
        row, those rows are exactly what is about to be cancelled. Clearing a
        queue of two finished transcripts and one running job therefore pasted
        the second one into the focused window (measured: `transcript B.`),
        while the first, reached before the flush, was discarded. Stopping
        every job first removes each deferred entry with its job, so there is
        nothing left for a flush to deliver. The "Not inserted" rows go with
        the rest of the panel: their transcripts stay in history.
        """
        self._dismiss_undelivered()
        # A result only the pace holds is not in the panel being cleared: it
        # shows as Done and is pasted when the restore window ends.
        tokens = [token for token, job in self._jobs.items() if not job.pace_held]
        had_foreground = self._active_request_token in tokens
        for token in tokens:
            if token not in self._jobs:
                continue
            self._request_job_stop(
                token,
                delivery=CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
            )
        if had_foreground and not self._new_recording_active():
            # The foreground transcription was canceled; reflect it in the
            # main overlay area instead of leaving a stale "Processing".
            self._paint_status_keeping_offer("Done", "Transcription canceled.")

    def _apply_concurrent_mode_to_jobs_in_flight(self) -> None:
        """Apply the configured mode to every transcription in flight when a
        new recording starts -- once its microphone is open: a refused start or
        a failed open leaves the jobs alone (`start_recording`).

        The result is never discarded: ``insert`` keeps it inserting into its
        captured window, ``history`` switches it to history-only, and ``cancel``
        asks the compute to stop (a transcript that still finishes is kept in
        history).

        Every job still computing, not only the one the overlay shows: a Retry
        takes the overlay's token without a recording starting, so the
        dictation that was in flight before it kept its delivery and was the
        one the mode skipped, while the retry -- a transcription in flight like
        any other, which would otherwise paste into its old window during or
        after the new dictation -- got it. A finished result waiting for its
        paste (`insertion_deferred`) and a job being stopped are not in flight.
        """
        mode = str(
            getattr(
                self._settings,
                "concurrent_transcription_mode",
                DEFAULT_CONCURRENT_TRANSCRIPTION_MODE,
            )
        )
        if mode not in (
            CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
            CONCURRENT_TRANSCRIPTION_MODE_CANCEL,
        ):
            return
        for job in list(self._jobs.values()):
            if job.aborting or job.insertion_deferred:
                continue
            if mode == CONCURRENT_TRANSCRIPTION_MODE_HISTORY:
                job.background_delivery = CONCURRENT_TRANSCRIPTION_MODE_HISTORY
            else:
                self._request_job_stop(
                    job.token,
                    delivery=CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
                )

    def _submit_batch_transcription(
        self,
        wav_bytes: bytes,
        settings: AppSettings,
        *,
        source_audio_path: str = "",
        source_recording_id: str | None = None,
        language_fallback_from: str = "",
        is_retry: bool = False,
        retry_reservation: contextlib.ExitStack | None = None,
    ) -> None:
        request_token = self._next_request_token()
        self._active_request_token = request_token
        self._last_transcribe_settings = replace(settings)
        self._store_request_audio(request_token, wav_bytes, settings)
        job = self._register_transcription_job(
            request_token,
            settings,
            "batch",
            source_audio_path=source_audio_path,
            source_recording_id=source_recording_id,
            language_fallback_from=language_fallback_from,
            is_retry=is_retry,
        )
        if retry_reservation is not None:
            job.retry_reservation = retry_reservation.pop_all()
        self._logger.info(
            "transcription_submitted token=%s mode=batch engine=%s model=%s "
            "audio_bytes=%d recording_id=%s",
            request_token,
            settings.engine,
            self._selected_model_name(settings),
            len(wav_bytes),
            job.source_recording_id or "n/a",
        )
        self._mark_last_recording_transcribing(job, settings)
        try:
            job.future = self._executor.submit(
                self._transcribe_worker,
                request_token,
                wav_bytes,
                settings,
                job,
            )
        except Exception as exc:
            # Same as the streaming finalize above, minus the lease: no worker
            # means no terminal signal, so the queue row sat at "Processing"
            # for the rest of the session and the recording -- often the only
            # copy -- was never offered for a retry.
            self._logger.exception(
                "Failed to schedule the transcription. token=%s",
                request_token,
            )
            self._on_transcription_failed(
                f"The transcription could not be started: {exc}",
                request_token=request_token,
            )

    def _has_undelivered_older_job(self, request_token: int) -> bool:
        """True while a recording started before this one is still working."""
        for token, job in list(self._jobs.items()):
            if token >= request_token:
                continue
            future = job.future
            if future is None or not future.done():
                return True
        return False

    def _stream_finalize_executor_for(
        self,
        settings: AppSettings,
        *,
        request_token: int | None = None,
    ):
        """Pick the worker a stream finalize should run on.

        Local (Nemotron) streaming finishes decoding with the loaded model, so
        it stays on the shared single worker that keeps model work serialized. A remote
        finalize only closes a WebSocket and returns the text the provider has
        already produced, so making it queue behind local model work is pure
        latency with nothing to protect.

        Order is the one thing that lane costs. Everything else runs on the
        single shared worker, so transcripts are delivered in the order their
        audio was recorded, and a foreground result additionally flushes the
        deferred older ones before pasting its own. Neither holds for a result
        that does not exist yet: a fast remote finalize can overtake an *older*
        job that is still transcribing — reachable by switching the engine
        between two dictations while the first one is still running — and the
        later dictation would be pasted first. While such a job exists the
        finalize joins the shared queue, which is exactly how it behaved before
        this lane was added.
        """
        if settings.engine == DEFAULT_ENGINE:
            return self._executor
        if request_token is not None and self._has_undelivered_older_job(request_token):
            return self._executor
        return self._stream_finalize_executor

    def _submit_stream_finalize(
        self,
        *,
        source_audio_path: str = "",
        wav_bytes: bytes = b"",
        source_recording_id: str | None = None,
    ) -> None:
        request_token = self._next_request_token()
        self._active_request_token = request_token
        settings = self._active_stream_settings or replace(self._settings)
        self._last_transcribe_settings = replace(settings)
        transcriber = self._active_stream_transcriber
        self._active_stream_transcriber = None
        runtime_lease = self._active_stream_runtime_lease
        self._active_stream_runtime_lease = None
        job = self._register_transcription_job(
            request_token,
            settings,
            "streaming",
            source_audio_path=source_audio_path,
            source_recording_id=source_recording_id,
        )
        job.runtime_transcriber = transcriber
        job.runtime_lease = runtime_lease
        # Local providers do not take a sender token. Their finalizer can
        # still fail before Cancel while the result is waiting for Qt.
        job.stream_audio_cancellation = (
            self._active_stream_audio_cancellation or StreamAudioCancellation()
        )
        self._active_stream_audio_cancellation = None
        # Capture has stopped, so no later microphone block can change this
        # session's loss marker. Keep it with the job across a Cancel or reset.
        with self._stream_preconnect_lock:
            if self._stream_preconnect_dropped:
                job.stream_incomplete_reason = "The speech service fell behind and the streaming audio buffer filled."
        if wav_bytes:
            # The session's audio, kept for Retry exactly as a batch job's
            # is: a finalize that fails promotes it under the job's own id.
            # With nothing registered the Error offered a Retry that
            # answered "No failed transcription to retry" while the slot
            # was emptied underneath (wave 15).
            self._store_request_audio(request_token, wav_bytes, settings)
        # Hand the in-flight handshake to the worker so it can wait for it
        # before stopping the stream.
        #
        # The generation and the preconnect buffer are deliberately left
        # alone. Retiring them here retired the session that is being
        # finalized: the connect thread's own `_flush_preconnect_buffer`
        # then failed its generation check and pushed nothing, and
        # `_finalize_stream_worker` -- which joins this very thread in
        # `_await_stream_connect` before calling `stop_stream()` -- finalized
        # a provider that had been handed no audio. Measured on the real
        # Deepgram provider: 20 buffered chunks, 0 binary frames on the
        # socket, an empty transcript, and because an empty transcript is the
        # silent-success branch, "Done / No speech detected" with the
        # recording marked completed and deleted (both retention settings
        # default to off). Retirement belongs where delivery already does it,
        # in `_reset_streaming_state`, which every terminal path runs.
        job.connect_thread = self._stream_connect_thread
        job.connect_done = self._stream_connect_done
        job.connect_generation = self._stream_connect_generation
        self._stream_connect_thread = None
        self._stream_connect_done = None
        self._stream_finalize_pending = True
        self._logger.info(
            "transcription_submitted token=%s mode=streaming engine=%s model=%s "
            "recording_id=%s",
            request_token,
            settings.engine,
            self._selected_model_name(settings),
            job.source_recording_id or "n/a",
        )
        self._mark_last_recording_transcribing(job, settings)
        try:
            job.future = self._stream_finalize_executor_for(
                settings,
                request_token=request_token,
            ).submit(self._finalize_stream_worker, request_token, transcriber, job)
        except Exception as exc:
            # `Executor.submit` raises once the pool has been shut down and
            # again when the interpreter cannot start a worker thread, and this
            # job already owns the live stream's runtime lease. Nothing else
            # runs the worker's `finally`, so that lease is never handed back:
            # `_transcriber_runtime_lock` is held for the process lifetime,
            # every later dictation silently builds its own isolated runtime,
            # and a preload waits forever for a lease with no owner. The
            # exception also escaped into the Qt slot that pressed stop, so the
            # overlay stayed on Processing with no error and no Retry.
            self._logger.exception(
                "Failed to schedule the streaming finalize. token=%s",
                request_token,
            )
            self._release_stream_job_runtime(job, abort=True)
            self._on_transcription_failed(
                f"The transcript could not be finalized: {exc}",
                request_token=request_token,
            )
            return
        self._flush_deferred_background_results()

    def _release_stream_job_runtime(
        self,
        job: _TranscriptionJob,
        *,
        abort: bool,
        interrupt_connect: bool = False,
    ) -> None:
        transcriber = job.runtime_transcriber
        runtime_lease = job.runtime_lease
        job.runtime_transcriber = None
        job.runtime_lease = None

        if not isinstance(runtime_lease, _TranscriberRuntimeLease):
            runtime_lease = None
        if not abort:
            self._release_stream_runtime_when_idle(runtime_lease, None)
            return
        if job.stream_audio_cancellation is not None:
            job.stream_audio_cancellation.cancel()
        connect_done = job.connect_done
        if connect_done is not None and not connect_done.done():
            self._retire_failed_stream_connect(job.connect_generation)
        self._abort_stream_runtime(
            transcriber,
            runtime_lease,
            connect_done=connect_done,
            interrupt_connect=interrupt_connect,
        )

    def _abort_stream_runtime(
        self,
        transcriber,
        runtime_lease: _TranscriberRuntimeLease | None,
        *,
        connect_done: concurrent.futures.Future[None] | None,
        interrupt_connect: bool = False,
    ) -> None:
        def abort_and_release(_connect_done=None) -> None:
            worker_done = self._abort_stream_for_cleanup(transcriber)
            self._release_stream_runtime_when_idle(runtime_lease, worker_done)

        if connect_done is not None and not connect_done.done():
            # A push already in progress may still call into the old provider.
            # Keep ownership until the handshake worker finishes, then abort
            # that session and let any native work return before releasing it.
            if interrupt_connect and not callable(
                getattr(transcriber, "stop_stream_cancellable", None)
            ):
                # A remote abort can unblock the connect before its own deadline.
                # If start_stream publishes late, the callback aborts it again.
                self._abort_stream_for_cleanup(transcriber)
            connect_done.add_done_callback(abort_and_release)
            return
        abort_and_release()

    @staticmethod
    def _release_stream_runtime_when_idle(
        runtime_lease: _TranscriberRuntimeLease | None, worker_done: object
    ) -> None:
        if runtime_lease is None:
            return
        if isinstance(worker_done, concurrent.futures.Future):
            worker_done.add_done_callback(lambda _worker: runtime_lease.release())
        else:
            runtime_lease.release()

    def _retry_guidance(
        self, *, has_retry_audio: bool | None = None, owns_last_recording: bool = True
    ) -> str:
        """The sentences after an error: Retry for `has_retry_audio`, and the
        last recording file only while it is the caller's own
        (`owns_last_recording`): a session that persisted nothing, or whose
        write was refused, named the previous recording as itself.
        """
        retry_available = (
            bool(self._last_failed_wav_bytes)
            if has_retry_audio is None
            else bool(has_retry_audio)
        )
        last_recording_available = (
            owns_last_recording and self._selectable_last_recording_path() is not None
        )
        if retry_available:
            parts = [
                "Captured audio is preserved in memory.",
                "Fix provider/settings if needed, then use Retry to transcribe the same recording again in its recorded language with the current engine and model.",
            ]
            if last_recording_available:
                parts.append(
                    f"You can also use {_USE_LAST_RECORDING_PATH} to transcribe the last recording file with another service or language."
                )
            return " ".join(parts)
        if last_recording_available:
            return (
                "This recording is still available as the last recording file. "
                f"Use {_USE_LAST_RECORDING_PATH} to transcribe it with the current settings or another service."
            )
        return "You can start a new recording and try again."

    # -- Model preloading -----------------------------------------------------

    @classmethod
    def _model_preload_key(cls, settings: AppSettings) -> _TranscriberIdentity:
        """Identity of the local runtime a preload prepares.

        Deliberately the *same* value as the transcriber cache key, not a
        parallel subset of it. While the two differed, a save that changed a
        field only the identity knew about condemned the loaded runtime and
        then skipped the preload that would rebuild it, because
        ``_local_model_preload_needed`` returns early while a preload with a
        "matching" key is running -- so the user was left on the Idle line with
        no model and no indication, and the next dictation paid a full cold
        load.
        """
        return cls._transcriber_identity(settings)

    def _set_preload_phase(self, generation: int, phase: str) -> None:
        with self._preload_result_lock:
            if generation == self._preload_generation:
                self._preload_phase = (generation, phase)

    def _note_preload_progress(self, generation: int, text: str) -> None:
        """Keep the preload runtime's latest line for the progress poll.

        Called on the preload worker; the 600 ms poll on the Qt thread is the
        only one that paints it, so every overlay rule it applies holds.
        """
        with self._preload_result_lock:
            if generation == self._preload_generation:
                self._preload_runtime_note = (generation, str(text))

    def _preload_is_updating_packages(self) -> bool:
        with self._preload_result_lock:
            return self._preload_runtime_note == (
                self._preload_generation,
                NODE_PACKAGES_UPDATING_TEXT,
            )

    def _preload_waits_for_another_model(
        self,
        model_name: str,
        model_dir: str,
    ) -> bool:
        """True while the preload wants the slot and another model holds it.

        The phase is already `download` at that point -- `_download_model_for
        _preload` sets it and *then* blocks inside `acquire` -- so every
        caller that renders download progress or the word "downloading" has to
        ask this as well.
        """
        if self._current_preload_phase() != _PRELOAD_PHASE_DOWNLOAD:
            return False
        return model_download_coordinator().downloading_other_model(
            model_name, model_dir
        )

    def _preload_phase_word(self) -> str:
        """What the preload is actually doing, for "the model is still ...".

        Saying "loading" while a multi-gigabyte fetch is running understates
        the wait; saying "downloading" during the load claims network activity
        for a model that is already complete on disk; and a preload still
        queued behind another one is doing neither, which is why it gets its
        own word rather than borrowing "loading".
        """
        phase = self._current_preload_phase()
        if phase == _PRELOAD_PHASE_DOWNLOAD:
            if self._preload_waits_for_another_model(
                self._preload_target_model or self._settings.model_size,
                str(getattr(self._settings, "model_dir", "") or ""),
            ):
                # Queued behind another model's download, so "downloading"
                # would claim network activity for a model nothing is
                # fetching.
                return "waiting for another model to finish"
            return "downloading"
        if phase == _PRELOAD_PHASE_QUEUED:
            return "waiting for another model to finish"
        return "loading"

    def _preload_owns_overlay(self) -> bool:
        """True while a running preload is writing the overlay's status line.

        ``show_idle_status`` would otherwise replace live download progress with
        "Idle" until the next 600 ms poll repaints it -- two content swaps and
        two window resizes for nothing.
        """
        preload = self._preload_future
        return preload is not None and not preload.done()

    def _current_preload_phase(self) -> str:
        """Phase of the preload that is running now, or "" when none is."""
        with self._preload_result_lock:
            phase = self._preload_phase
            generation = self._preload_generation
        if phase is None or phase[0] != generation:
            return ""
        return phase[1]

    def _matching_model_preload_running(self, settings: AppSettings) -> bool:
        if settings.engine != DEFAULT_ENGINE:
            return False
        key = self._model_preload_key(settings)
        with self._preload_result_lock:
            target_matches = self._preload_target_key == key
            preload = self._preload_future
        return bool(target_matches and preload is not None and not preload.done())

    def _local_model_preload_needed(self, settings: AppSettings) -> bool:
        """True unless the shared cache already holds exactly this runtime.

        A settings save that changes nothing a transcriber is built from leaves
        the preloaded model valid, so re-running the preload would close a
        loaded model and load the identical one again.
        """
        if settings.engine != DEFAULT_ENGINE:
            return False
        if self._matching_model_preload_running(settings):
            # This exact runtime is already being prepared; restarting would
            # cancel that generation and start the same load from the top.
            return False
        key = self._model_preload_key(settings)
        with self._preload_result_lock:
            result = self._preload_results.get(key)
        if result is None or result[1] is not None:
            # Never preloaded, or the last attempt for this key failed. Retry:
            # a save is exactly when the user expects a broken model to be
            # picked up again.
            return True
        with self._transcriber_runtime_state_lock:
            if self._pending_transcriber_cache_reset:
                # The runtime is still in use but already condemned, so the
                # successful preload above will not survive its release.
                return True
        with self._transcriber_cache_lock:
            cached_key = self._transcriber_cache_key
        return cached_key != self._transcriber_identity(settings)

    def _model_preload_failure(self, settings: AppSettings) -> str | None:
        if settings.engine != DEFAULT_ENGINE:
            return None
        key = self._model_preload_key(settings)
        with self._preload_result_lock:
            result = self._preload_results.get(key)
        if result is None:
            return None
        _generation, failure = result
        return failure

    def _record_model_preload_result(
        self,
        key: tuple[object, ...],
        generation: int,
        failure: str | None,
    ) -> None:
        with self._preload_result_lock:
            current = self._preload_results.get(key)
            if current is None or current[0] <= generation:
                self._preload_results[key] = (generation, failure)
            if len(self._preload_results) > 64:
                oldest_keys = sorted(
                    self._preload_results,
                    key=lambda result_key: self._preload_results[result_key][0],
                )
                for stale_key in oldest_keys[: len(self._preload_results) - 64]:
                    if stale_key != self._preload_target_key:
                        self._preload_results.pop(stale_key, None)

    def _cancel_preload_generation(
        self, generation: int, *, discard_staging: bool = False
    ) -> None:
        with self._preload_result_lock:
            self._preload_canceled_generations.setdefault(generation, False)
            if discard_staging:
                self._preload_discard_staging_generations.add(generation)

    def _preload_generation_was_canceled(self, generation: int) -> bool:
        with self._preload_result_lock:
            return generation in self._preload_canceled_generations

    def _finish_canceled_preload(
        self,
        key: tuple[object, ...],
        generation: int,
        message: str = "Model preload canceled.",
    ) -> None:
        with self._preload_result_lock:
            self._preload_canceled_generations[generation] = True
        self._record_model_preload_result(key, generation, None)
        self.model_preload_done.emit(generation, False, message)

    def _wait_for_selected_model_preload(
        self,
        settings: AppSettings,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> None:
        """Wait off the Qt thread for the exact selected local model preload.

        Batch transcription must never race a matching preload by constructing
        a second runtime, and must never silently substitute another model.
        """
        if settings.engine != DEFAULT_ENGINE:
            return
        key = self._model_preload_key(settings)
        with self._preload_result_lock:
            preload = self._preload_future if self._preload_target_key == key else None
        if preload is not None and hasattr(preload, "result"):
            try:
                while True:
                    if cancel_check is not None and cancel_check():
                        raise TranscriptionCanceled()
                    try:
                        if hasattr(preload, "done") and preload.done():
                            preload.result()
                        else:
                            preload.result(timeout=0.1)
                        break
                    except concurrent.futures.TimeoutError:
                        continue
            except concurrent.futures.CancelledError:
                pass
            except TranscriptionCanceled:
                raise
            except Exception as exc:
                self._logger.warning("Selected model preload worker failed: %s", exc)

        if cancel_check is not None and cancel_check():
            raise TranscriptionCanceled()

        failure = self._model_preload_failure(settings)
        if failure is not None:
            raise TranscriptionError(failure)

    def _transcription_error_text(
        self, settings: AppSettings, exc: TranscriptionError
    ) -> str:
        """What the overlay shows for a transcriber's refusal.

        A local model that is missing while "Never download models" is on has a readable
        text (`_model_missing_offline_text`); the transcriber's own wording, with
        its raw id and a docs path, goes to the log. Any other error is shown as
        it was raised.
        """
        if not isinstance(exc, ModelNotCachedError):
            return str(exc)
        self._logger.warning("Selected model is not cached: %s", exc)
        return _model_missing_offline_text(settings.model_size)

    def _start_retirement_download(self) -> concurrent.futures.Future | None:
        """Fetch the successor of a retired model the start just moved the user to.

        The start-up notice says the successor "is downloading now", so it has to
        be: a Node/ONNX model is not preloaded while "Keep ONNX model loaded" is
        off, and without this the download would only start inside the first
        dictation. Only the download runs, never a load, whatever that setting
        says, and through the same single slot as every other download (a model
        already on disk, offline mode and a runtime this PC cannot run all end it
        at once). A failure is logged; the first dictation then reports it.
        """
        settings = replace(self._settings)
        if settings.engine != DEFAULT_ENGINE or settings.offline_mode:
            return None
        if not any(
            move["engine"] == DEFAULT_ENGINE and move["to"] == settings.model_size
            for move in settings.pending_model_moves
        ):
            return None
        # The work may wait behind the start's own preload on the single worker.
        # It belongs to the choice it was queued under, not to a preload
        # generation: while the current settings still select that engine, model
        # and model directory with offline mode off, only the quit ends it
        # (`_retirement_download_wanted`), so an unrelated Settings save, which
        # restarts the preload, cannot cut it off and restart it from zero. A
        # changed selection ends it, queued or already downloading.
        target = (settings.model_size, str(settings.model_dir or ""))
        self._retirement_download = target

        def work() -> None:
            try:
                if self._retirement_download_wanted():
                    self._download_model_for_preload(settings, retirement=True)
            except RuntimeError as exc:
                self._logger.warning(
                    "Download of the moved-to model %s failed: %s",
                    settings.model_size,
                    exc,
                )
            finally:
                if self._retirement_download == target:
                    self._retirement_download = None

        try:
            return self._preload_executor.submit(work)
        except RuntimeError:
            self._retirement_download = None
            self._logger.warning("Download of the moved-to model was not scheduled")
            return None

    def _retirement_download_wanted(self) -> bool:
        """True while the queued successor download should still run: the app is
        not quitting and the current settings select that same local model in
        that same model directory with offline mode off."""
        target = self._retirement_download
        current = self._settings
        return (
            target is not None
            and not self._shutdown_started
            and current.engine == DEFAULT_ENGINE
            and not current.offline_mode
            and (current.model_size, str(getattr(current, "model_dir", "") or ""))
            == target
        )

    def _stop_running_preload(self) -> None:
        """End the current preload generation and its download.

        Except the successor's download while it is still wanted
        (`_retirement_download_wanted`): that one is kept, because a Settings
        save that changed nothing about it would otherwise throw away a
        multi-gigabyte download and start it again from zero. The generation's
        load is skipped instead (`_preload_load_skipped_generations`); the
        preload this save starts queues behind it on the single worker, finds the
        model on disk and loads it.
        """
        generation = self._preload_generation
        if self._retirement_download_wanted():
            with self._preload_result_lock:
                self._preload_load_skipped_generations.add(generation)
        else:
            self._cancel_preload_generation(generation)
        self._terminate_preload_download_process()

    def _start_local_model_preload(self, *, after_resume: bool = False) -> None:
        """Load the selected local model in the background.

        ``after_resume``: the load that replaces the runtime a wake from sleep
        closed (`_run_resume_preload`). It paints its start line only where a
        delayed writer may paint, and a failure is neither recorded for the
        next dictation nor shown: it is retried, and past the retries the
        model loads at first use, as it did before this load existed.
        """
        self._resume_preload_generation = None
        if self._settings.model_size in LOCAL_WEBGPU_MODEL_SIZES and not bool(
            getattr(self._settings, "keep_onnx_model_loaded", False)
        ):
            self._preload_progress_timer.stop()
            self._preload_target_model = None
            self._preload_future = None
            self._stop_running_preload()
            with self._preload_result_lock:
                self._preload_generation += 1
                self._preload_target_key = None
            self._preload_cancel_requested = False
            self.show_idle_status()
            return

        previous = self._preload_future
        self._stop_running_preload()
        self._preload_cancel_requested = False
        if previous is not None and not previous.done():
            try:
                previous.cancel()
            except Exception:
                pass
        settings = replace(self._settings)
        key = self._model_preload_key(settings)
        with self._preload_result_lock:
            self._preload_generation += 1
            generation = self._preload_generation
            self._preload_canceled_generations.pop(generation, None)
            self._preload_target_key = key
            self._preload_results[key] = (generation, None)
            # Not DOWNLOAD yet: `_preload_executor` runs one worker at a time,
            # so this one may sit queued behind an unrelated model's load for
            # minutes. Claiming the download phase there printed a frozen
            # "Downloading ... approx. 100%" for a model nothing was fetching.
            self._preload_phase = (generation, _PRELOAD_PHASE_QUEUED)
        if after_resume:
            self._resume_preload_generation = generation
        if not after_resume or self._preload_line_may_paint():
            self._paint_status_keeping_offer("Processing", "Loading selected model...")
        self._preload_target_model = settings.model_size
        self._preload_speed_tracker.reset()
        try:
            # The keyword only when it differs from the default, so the
            # ordinary preload's call is the one it always was.
            preload_future = self._preload_executor.submit(
                self._preload_model_worker,
                settings,
                generation,
                key,
                **({"record_failure": False} if after_resume else {}),
            )
        except Exception as exc:
            # `Executor.submit` raises once the pool has been shut down and
            # when the interpreter cannot start a worker thread (`RuntimeError`,
            # or `MemoryError` when the stack cannot be allocated). The result
            # slot above already says "in progress" and the overlay says
            # "Loading", and no worker will ever complete this generation,
            # so letting it escape left both saying so for good. Report it
            # through the slot a failed worker uses: the failure is recorded
            # against the key, so the next dictation raises it instead of
            # substituting a model, and the next settings save retries.
            failure = f"Model preload could not be started: {exc}"
            self._logger.exception("Model preload worker could not be scheduled")
            # `previous` is still installed, and it is what
            # `_matching_model_preload_running` and `_preload_owns_overlay`
            # read. A worker that `cancel()` could not stop -- it had already
            # started -- kept both answering "running" for the *new* key, so
            # the save the user made to fix the problem found nothing to
            # retry until that stale worker finished -- for a preload worker,
            # its model load -- and the idle line stayed off the overlay for
            # as long.
            with self._preload_result_lock:
                self._preload_future = None
            # A post-resume load records nothing: the next dictation then
            # loads at first use instead of being refused.
            self._record_model_preload_result(
                key, generation, None if after_resume else failure
            )
            self._on_model_preload_done(generation, False, failure)
            return
        with self._preload_result_lock:
            if generation == self._preload_generation:
                self._preload_future = preload_future
        if preload_future is not None and not preload_future.done():
            self._preload_progress_timer.start()
        else:
            self._preload_progress_timer.stop()

    def _stream_ending_has_only_its_offer(self) -> bool:
        return (
            self._insert_action_append is not None
            and not self._insert_action_rows
            and not self._insert_offer_may_have_pasted
        )

    def _repaste_carries_offer(
        self,
        *,
        rows: Sequence[_UndeliveredInsert],
        rowless_offer_revision: int | None,
        whole_delivery: object | None,
        fallback_result: _RepasteResult | None,
    ) -> bool:
        """Does this re-paste carry the pending offer's own dictation?

        The offer retires on success and becomes possibly pasted after an
        uncertain send. Use the actual rows, the Insert button's offer
        revision, or the whole result's identity. The same words can belong
        to a different batch result while the stream's ending is still missing.
        """
        if not self._insert_action_text:
            return False
        if rows:
            listed = self._still_insertable(self._insert_action_rows)
            return bool(listed) and all(
                any(row is pasted for pasted in rows) for row in listed
            )
        if self._insert_action_rows:
            return False
        if rowless_offer_revision is not None:
            return rowless_offer_revision == self._insert_offer_revision
        if self._insert_action_append is not None:
            return whole_delivery is self._insert_action_append.delivery
        return (
            fallback_result is not None
            and fallback_result is self._insert_action_fallback_result
        )

    def _edit_reaches(
        self,
        text: str,
        rows: Sequence[_UndeliveredInsert] = (),
        entry: TranscriptHistoryEntry | None = None,
    ) -> bool:
        """Whether the overlay's Edit, which edits the shown transcript and
        its history entry, also edits ``text`` -- a failed or doubtful paste
        of it, or the tail of it a streaming finalize could not insert.

        Then Edit is enabled on the Error that offers ``text`` (owner's rule
        2026-10-09): an edit there is what Insert and the re-paste paste.
        ``rows`` are the listed rows ``text`` is built from, if any: then
        the shown entry must be one of theirs. Matched by text alone, a
        failed F10 of another dictation's "okay." row enabled Edit, and the
        edit went to the shown "okay." entry while the row kept its text.
        Without rows, ``entry`` is the history entry ``text`` belongs to
        (`_insert_action_entry`), and it must be the shown one: a failed
        re-paste of another dictation's "okay." is no tail of a shown
        "Alles okay.".
        """
        shown = self._last_history_entry
        if shown is None or tail_prefix(self._last_transcript, text) is None:
            return False
        if rows:
            return any(
                part_entry == shown for row in rows for part_entry, _part in row.parts
            )
        return entry is not None and entry == shown

    def _preload_abort_hint(self, action: str) -> str:
        """The " Use Cancel to <action>." sentence, or the hotkey, or the tray.

        With an Insert offer pending the progress line is painted as an
        Error whose action slot holds Insert (or a disabled Cancel), so the
        button the sentence named was not on screen for the length of a
        multi-gigabyte fetch. The cancel hotkey still reaches
        `_cancel_model_preload_if_running`; without one -- none configured,
        or its registration failed -- nothing on the overlay aborts the
        download, and the tray's cancel entry, which every configuration
        has, is named. Dropping the sentence left a multi-gigabyte fetch
        with no way out on screen and no explanation.
        """
        if not self._insert_action_text:
            return f" Use Cancel to {action}."
        hotkey = str(self._settings.cancel_hotkey or "").strip()
        if hotkey and self._cancel_hotkey_registration_ok:
            return f" Press {hotkey} to {action}."
        return f" Use the tray's {TRAY_CANCEL_ACTION_LABEL} to {action}."

    def preload_download_progress(self) -> DownloadBytesSample | None:
        """The preload download's own byte counters, if it is reporting any.

        The Settings Local tab renders a controller-started download as its
        own, so it needs the same numbers this overlay line uses rather than
        a second measurement of the directory.
        """
        with self._preload_download_lock:
            process = self._preload_download_process
        return model_download_process_progress(process)

    def preload_download_mirror_host(self) -> str:
        """The ModelScope host serving the preload download, "" for the Hub."""
        with self._preload_download_lock:
            process = self._preload_download_process
        return model_download_process_mirror_host(process)

    def _preload_progress_detail(self) -> str:
        model_name = self._preload_target_model or self._settings.model_size
        model_dir = str(getattr(self._settings, "model_dir", "") or "")
        if self._preload_waits_for_another_model(model_name, model_dir):
            # Same reason as the cross-process case below, one layer in: the
            # slot is held by a *different* model, so nothing is writing to
            # this one's destination and any percentage rendered for it is
            # invented. Measured before this: a frozen "approx. 60% (919/1531
            # MB), measuring speed" for as long as the other download took.
            return (
                f"Waiting for another model download to finish before "
                f"downloading '{model_name}'. You can start recording now; "
                "transcription waits for this model."
                f"{self._preload_abort_hint('abort')}"
            )
        if model_download_coordinator().waiting_for_other_process():
            # There is no worker progress while another process owns the slot.
            return (
                f"Waiting for another program to finish using the model "
                f"cache before downloading '{model_name}'. You can start "
                "recording now; transcription waits for this model."
                f"{self._preload_abort_hint('abort')}"
            )
        phase = self._current_preload_phase()
        # Both lines below name the way out like the download lines do:
        # with an Insert offer pending the action slot holds Insert, so a
        # line without the sentence left the queued phase (minutes behind
        # another model's load) and the load phase with neither a Cancel
        # button nor a word about one on screen.
        if phase == _PRELOAD_PHASE_QUEUED:
            return (
                f"Waiting for the previous model before preparing "
                f"'{model_name}'. You can start recording now; transcription "
                "waits for this model."
                f"{self._preload_abort_hint('abort the preload')}"
            )
        if phase == _PRELOAD_PHASE_LOAD and self._preload_is_updating_packages():
            # npm is installing the packages the runner needs, for 11 s to
            # over a minute; "Loading into memory" hid that, and npm cannot
            # be aborted, so no Cancel sentence either.
            return (
                f"{NODE_PACKAGES_UPDATING_TEXT} You can start recording now; "
                "transcription waits for this model."
            )
        if phase == _PRELOAD_PHASE_LOAD:
            # Nothing is being fetched while the runtime loads into memory.
            return (
                f"Loading '{model_name}' into memory. You can start recording "
                "now; transcription waits for this model."
                f"{self._preload_abort_hint('abort loading')}"
            )
        sample = self.preload_download_progress()
        progress = self._preload_speed_tracker.measure(
            model_name,
            0 if sample is None else sample.downloaded_bytes,
            reported_total_bytes=0 if sample is None else sample.total_bytes,
            display_name=_local_model_display_name(model_name),
            from_downloader=sample is not None,
            rate_bytes=None if sample is None else sample.transferred_bytes,
            reading_at=None if sample is None else sample.measured_at,
        )
        detail = format_model_download_progress(
            progress,
            include_progress_bar=True,
            mirror_host=self.preload_download_mirror_host(),
        )

        return (
            f"{detail} You can start recording now; transcription waits for "
            f"this model.{self._preload_abort_hint('abort download')}"
        )

    @QtCore.Slot()
    def _on_preload_progress_poll(self) -> None:
        preload = self._preload_future
        if preload is None or preload.done():
            self._preload_progress_timer.stop()
            return
        if not self._preload_line_may_paint():
            return

        try:
            detail = self._preload_progress_detail()
        except Exception:
            detail = "Loading model..."
        self._paint_status_keeping_offer("Processing", detail, compact=False)

    def _preload_line_may_paint(self) -> bool:
        """Whether a preload's status line may replace what the overlay shows.

        Asked by the 600 ms progress poll and by the post-resume load, which
        both write seconds after anything the user did.
        """
        # Do not overwrite the states of an active session. That includes a
        # foreground transcription in flight: after `stop_recording` there
        # is no capture and no stream, only the request token, and a model
        # changed in Settings while a dictation was still transcribing
        # painted the download progress over "Transcribing audio...".
        if self._overlay_session_active():
            return False

        # Nor a finished one. Done carries the transcript, and Error carries
        # the reason plus the Retry or Insert action that is the only way to
        # recover the recording -- and this poll repaints every 600 ms, so a
        # preload running while a queued transcription finished (the user
        # changes the model in Settings while one is still in flight) replaced
        # both with "Loading model...". `_overlay_session_active` cannot see
        # this: a delivered result has already cleared its request token.
        # The one Error it does repaint is the offer the painter itself
        # wrote -- an insert still pending while a preload runs -- which
        # otherwise froze the progress line for the whole download.
        if (
            self._overlay.state in {"Done", "Error"}
            and not self._offer_painted_is_on_screen()
        ):
            return False
        # What is on screen may be under the user's hands: `set_state`
        # scrolls back to the rest position and `setText` drops any
        # selection, so repainting every 600 ms made reading or selecting
        # the pending transcript beside an offer impossible for the length
        # of the download -- and, gated on the offer alone, the progress
        # line itself was still repainted over whatever the user had
        # selected in it. Scrolled or selected, the detail is left alone.
        return not self._overlay.detail_is_being_read

    def _preload_model_worker(
        self,
        settings: AppSettings,
        generation: int,
        key: tuple[object, ...],
        *,
        record_failure: bool = True,
    ) -> None:
        """Background worker: eagerly load the configured local model.

        ``record_failure`` False (the post-resume load): a failed load is
        reported to `_on_model_preload_done` but not recorded against the
        key, so the next dictation loads at first use instead of raising it.
        """
        self._set_preload_phase(generation, _PRELOAD_PHASE_DOWNLOAD)
        download_error: RuntimeError | None = None
        try:
            self._download_model_for_preload(settings, generation)
        except RuntimeError as exc:
            if isinstance(
                exc, ModelDownloadCanceled
            ) or self._preload_generation_was_canceled(generation):
                self._finish_canceled_preload(
                    key, generation, "Model download canceled."
                )
                return
            # Download failed but cached models may still be usable. If the
            # load then fails too, the user is told about the download (what
            # they can act on), not the load's own message about a missing file.
            self._logger.warning("Model download failed: %s", exc)
            download_error = exc

        with self._preload_result_lock:
            load_skipped = generation in self._preload_load_skipped_generations
        if load_skipped or self._preload_generation_was_canceled(generation):
            self._finish_canceled_preload(key, generation)
            return

        self._set_preload_phase(generation, _PRELOAD_PHASE_LOAD)
        runtime_lease: _TranscriberRuntimeLease | None = None
        try:
            runtime_lease = self._acquire_transcriber_runtime(
                settings,
                allow_isolated=False,
            )
            if self._preload_generation_was_canceled(generation):
                self._finish_canceled_preload(key, generation)
                return
            transcriber = runtime_lease.transcriber
            # A transcriber that finds its model missing downloads it from its
            # own load path, and that download waits for the machine-wide slot
            # with *this* check as its only interrupt. Without it Cancel could
            # not reach the wait at all: the overlay's Cancel kills only the
            # preload's own download subprocess, so a load-path download --
            # which is the only one when the model looks cached, or when the
            # preload download failed and was swallowed as a warning above --
            # blocked until the other holder released the slot. Cleared in the
            # `finally` for the same reason a batch job clears it: the runtime
            # is shared and cached for the app's lifetime.
            self._set_transcriber_cancel_check(
                transcriber,
                lambda: self._preload_generation_was_canceled(generation),
            )
            # What the runtime reports while it starts, for the progress poll:
            # a source checkout's JavaScript package update runs here.
            self._set_transcriber_progress_callback(
                transcriber,
                lambda text: self._note_preload_progress(generation, text),
            )
            # Any local runtime that can preload should: skipping one makes the
            # first dictation pay the full cold load while the overlay has
            # already announced "Model loaded", and a broken install goes
            # undetected until the user speaks.
            preload = getattr(transcriber, "preload_model", None)
            if callable(preload):
                preload()
        except TranscriptionCanceled:
            # The transcriber's own download reached the cancelled download
            # slot (the check installed above, or shutdown). That is not a
            # broken model: the branch below would both show "could not be
            # loaded" and *persist* that failure for this key, so the next
            # dictation would re-raise it instead of retrying.
            #
            # Condemn the runtime the way the failure branch does. `None` is
            # the *success* sentinel for `_local_model_preload_needed`, and
            # the cached key already matches this settings snapshot, so
            # without this a half-loaded runtime would be reported as
            # preloaded and never retried.
            if runtime_lease is not None:
                with self._transcriber_runtime_state_lock:
                    self._pending_transcriber_cache_reset = True
            self._finish_canceled_preload(key, generation)
            return
        except Exception as exc:
            # Condemn first, then decide what to report. The cancel branch
            # below returns, and it used to return from *above* this block --
            # so a cancel that surfaced as a plain exception left the
            # half-loaded runtime in the cache and recorded `None`, which is
            # the *success* sentinel `_local_model_preload_needed` reads. The
            # next dictation then transcribed with a partially initialized
            # runtime and never retried the load. The two arms on either side
            # of this one both condemn unconditionally; this one did not.
            #
            # Reachable whenever a load fails for an ordinary reason while a
            # cancel is pending -- a corrupt snapshot, a missing Node runtime,
            # a process that will not spawn. (An earlier version of this
            # comment named the Cohere/Granite child-kill as the case. That is
            # wrong twice over: the kill raises `TranscriptionCanceled`, which
            # the arm above already handles, and it lives in `transcribe_batch`
            # -- `local_webgpu_asr.preload_model` is `_ensure_process()` with
            # no cancel check at all.)
            if runtime_lease is not None:
                with self._transcriber_runtime_state_lock:
                    self._pending_transcriber_cache_reset = True
            if self._preload_generation_was_canceled(generation):
                self._finish_canceled_preload(key, generation)
                return
            self._logger.warning(
                "Model preload failed for %s: %s", settings.model_size, exc
            )
            failure = _preload_failure_text(settings, exc, download_error)
            self._record_model_preload_result(
                key, generation, failure if record_failure else None
            )
            self.model_preload_done.emit(generation, False, failure)
            return
        except BaseException as exc:
            # Without this the signal below is never emitted: the preload never
            # resolves, `_preload_phase` keeps answering for a preload that
            # ended -- breaking its documented "empty when none is running"
            # contract -- and the recording-start notice goes on naming a
            # phase forever.
            self._logger.exception("Model preload raised a BaseException")
            if runtime_lease is not None:
                with self._transcriber_runtime_state_lock:
                    self._pending_transcriber_cache_reset = True
            # Copied from the arm above, and the cancel check has to come with
            # it. `_record_model_preload_result(key, generation, failure)`
            # *persists* that string, and `toggle_recording` reads it before
            # every dictation -- so a user who pressed Cancel got a hard
            # "could not be loaded" error on their next recording instead of a
            # retry, which is exactly what the `TranscriptionCanceled` arm
            # above documents and avoids.
            if self._preload_generation_was_canceled(generation):
                self._finish_canceled_preload(key, generation)
                return
            failure = _preload_failure_text(settings, exc, download_error)
            self._record_model_preload_result(
                key, generation, failure if record_failure else None
            )
            self.model_preload_done.emit(generation, False, failure)
            return
        finally:
            if runtime_lease is not None:
                # Before the release, so the next owner of the shared runtime
                # never inherits this preload's generation check -- and
                # guarded, like the other two clear sites, because skipping
                # `release()` would strand `_transcriber_runtime_lock` for the
                # process lifetime: every later preload and import would block
                # forever and every dictation would quietly build its own
                # isolated multi-gigabyte runtime.
                try:
                    try:
                        self._set_transcriber_cancel_check(
                            runtime_lease.transcriber, None
                        )
                    except BaseException:
                        self._logger.exception(
                            "Failed to clear the preload transcriber cancel hook"
                        )
                    try:
                        self._set_transcriber_progress_callback(
                            runtime_lease.transcriber, None
                        )
                    except BaseException:
                        self._logger.exception(
                            "Failed to clear the preload transcriber progress callback"
                        )
                finally:
                    runtime_lease.release()

        if self._preload_generation_was_canceled(generation):
            self._finish_canceled_preload(key, generation)
            return
        self._record_model_preload_result(key, generation, None)
        self.model_preload_done.emit(
            generation,
            True,
            f"Model loaded: {settings.model_size}",
        )

    @QtCore.Slot(int, bool, str)
    def _on_model_preload_done(
        self,
        generation: int,
        success: bool,
        message: str,
    ) -> None:
        if self._shutdown_started:
            return
        with self._preload_result_lock:
            canceled = self._preload_canceled_generations.pop(generation, False)
            self._preload_discard_staging_generations.discard(generation)
            self._preload_load_skipped_generations.discard(generation)
            cleanup_note = self._preload_cleanup_notes.pop(generation, "")
            if generation != self._preload_generation:
                self._logger.info(
                    "Ignoring stale model preload completion generation=%s current=%s",
                    generation,
                    self._preload_generation,
                )
                if cleanup_note:
                    # The model was switched while it downloaded, and the
                    # new preload's progress line owns the overlay: the
                    # partials a scanner still holds are logged, not painted.
                    self._logger.warning(
                        "Retired model preload generation=%s left partials:%s",
                        generation,
                        cleanup_note,
                    )
                return
            # Nothing is downloading or loading any more. Leaving the last
            # phase behind made `_current_preload_phase()` keep answering
            # "load" forever, contradicting its own "or empty when none is
            # running" contract for any later reader.
            self._preload_phase = None
        self._preload_progress_timer.stop()
        self._preload_target_model = None
        self._terminate_preload_download_process()
        session_active = self._overlay_session_active()

        ready_model = self._settings.model_size
        after_resume = generation == self._resume_preload_generation
        self._resume_preload_generation = None
        if after_resume and (success or self._preload_cancel_requested):
            self._resume_preload_attempts_left = 0

        if self._preload_cancel_requested:
            self._preload_cancel_requested = False
            if not session_active:
                self._paint_status_keeping_offer(
                    "Done", "Model preload canceled." + cleanup_note
                )
                QtCore.QTimer.singleShot(1200, self.show_idle_status)
            return

        if after_resume and not success and not canceled:
            self._on_resume_preload_failed(message, session_active=session_active)
            return

        if success:
            self._logger.info("Model preload: %s", message)
            if not session_active and (
                not after_resume or self._preload_line_may_paint()
            ):
                self._paint_status_keeping_offer(
                    "Done",
                    f"Model '{ready_model}' is ready.",
                )
                QtCore.QTimer.singleShot(1800, self.show_idle_status)
            elif not session_active:
                # A post-resume load whose line the user is reading (or that
                # never painted over a result): it is not replaced now, but
                # it must not keep saying "Loading" once the reader lets go.
                self._return_to_idle_after_preload_line()
            else:
                self._logger.info(
                    "Model '%s' became ready during active recording.", ready_model
                )
        else:
            self._logger.warning("Model preload failed: %s", message)
            if canceled:
                # A Settings save that leaves the local engine cancels the
                # running generation without bumping it and without
                # `_preload_cancel_requested`, so the worker's "Model
                # download canceled." arrives here. It carries the cleanup's
                # count like the explicit-cancel arm above; measured painted
                # without it on that road while a scanner held the partials.
                if not session_active:
                    self._paint_status_keeping_offer("Done", message + cleanup_note)
                    QtCore.QTimer.singleShot(1200, self.show_idle_status)
            else:
                if session_active:
                    self._logger.warning(
                        "Suppressing preload error overlay during active session: %s",
                        message,
                    )
                else:
                    self._paint_status_keeping_offer("Error", message)

    @QtCore.Slot()
    def _return_to_idle_after_preload_line(self) -> None:
        """Replace a finished preload's "Loading" line with the idle line once
        nobody reads it; leave anything else on screen alone."""
        if (
            self._shutdown_started
            or self._overlay_session_active()
            or self._overlay.state != "Processing"
        ):
            return
        if self._overlay.detail_is_being_read:
            QtCore.QTimer.singleShot(
                _PRELOAD_IDLE_RECHECK_MS, self._return_to_idle_after_preload_line
            )
            return
        self.show_idle_status()

    def _on_resume_preload_failed(self, message: str, *, session_active: bool) -> None:
        """Retry the post-resume load, or give up quietly past the budget.

        Not painted as an Error: right after a wake the GPU driver may still
        be starting, and nothing is lost -- the model loads at the next
        dictation if every attempt fails, and that dictation reports a model
        that really cannot load.
        """
        if self._resume_preload_attempts_left > 0 and not self._shutdown_started:
            self._logger.warning(
                "resume_preload_failed retry_in_ms=%d attempts_left=%d: %s",
                RESUME_PRELOAD_RETRY_DELAY_MS,
                self._resume_preload_attempts_left,
                message,
            )
            self._resume_preload_timer.start(RESUME_PRELOAD_RETRY_DELAY_MS)
        else:
            self._logger.warning(
                "resume_preload_gave_up (the model loads at the next dictation): %s",
                message,
            )
        # The worker emitted before its `finally` releases the lease, and a
        # failed load's release closes the runtime (seconds for the Node
        # runner), so the future is not done yet and `show_idle_status` would
        # still see a preload owning the overlay -- with the progress poll
        # already stopped, "Loading selected model..." stayed for good. The
        # attempt is over; the retry timer starts a new future.
        with self._preload_result_lock:
            self._preload_future = None
        if not session_active and (
            self._overlay.state == "Processing" or self._offer_painted_is_on_screen()
        ):
            # The preload's own "Loading" line, alone or over a pending
            # offer: nothing else paints that while no session runs.
            self.show_idle_status()

    # -- Transcription workers ------------------------------------------------

    @staticmethod
    def _correct_completed_batch(text: str, settings: AppSettings) -> str:
        # Gap markers describe missing audio and govern recording retention.
        if not settings.personal_corrections or transcript_has_gap(text):
            return text
        corrected = apply_personal_corrections(text, settings.personal_corrections)
        return text if transcript_has_gap(corrected) else corrected

    def _transcribe_worker(
        self,
        request_token: int,
        wav_bytes: bytes,
        settings: AppSettings,
        job: _TranscriptionJob | None = None,
    ) -> None:
        worker_started_at = time.perf_counter()
        init_started_at = worker_started_at
        transcriber = None
        runtime_lease: _TranscriberRuntimeLease | None = None
        init_elapsed_ms = 0
        transcribe_started_at: float | None = None
        runtime_start_ms_before: object = None
        outcome = "initialization_error"
        terminal_kind = "failed"
        terminal_payload = "Transcriber initialization failed."
        try:
            # Skip a job that was canceled before its compute/upload started.
            if job is not None and job.aborting:
                self._logger.info(
                    "transcription_skipped_before_start token=%s engine=%s model=%s "
                    "audio_bytes=%d",
                    request_token,
                    settings.engine,
                    self._selected_model_name(settings),
                    len(wav_bytes),
                )
                outcome = "canceled_before_start"
                terminal_kind = "canceled"
                terminal_payload = ""
                raise TranscriptionCanceled()

            self._wait_for_selected_model_preload(
                settings,
                cancel_check=lambda: bool(
                    self._shutdown_started or (job is not None and job.aborting)
                ),
            )
            # A live stream can still lease the shared runtime while this batch
            # job runs on the single worker lane. Allowing an exact-settings
            # isolated runtime avoids a cycle where the batch waits for the
            # stream lease while the queued stream finalizer waits for this job.
            runtime_lease = self._acquire_transcriber_runtime(settings)
            transcriber = runtime_lease.transcriber
            init_elapsed_ms = round((time.perf_counter() - init_started_at) * 1000)
            self._set_transcriber_progress_callback(
                transcriber,
                lambda detail: self.transcription_progress.emit(
                    request_token,
                    str(detail),
                ),
            )
            if job is not None:
                self._set_transcriber_cancel_check(transcriber, lambda: job.aborting)
            runtime_start_ms_before = getattr(
                transcriber, "runtime_start_ms_total", None
            )
            transcribe_started_at = time.perf_counter()
            text = transcriber.transcribe_batch(wav_bytes)
            if not str(text or "").strip() and (job is None or job.mode != "streaming"):
                outcome = "empty_transcript"
                terminal_kind = "failed"
                terminal_payload = _EMPTY_MODEL_TRANSCRIPT_MESSAGE
            else:
                outcome = "success"
                terminal_kind = "ready"
                terminal_payload = (
                    self._correct_completed_batch(text, settings)
                    if job is None or job.mode != "streaming"
                    else text
                )
        except TranscriptionCanceled:
            outcome = "canceled"
            terminal_kind = "canceled"
            terminal_payload = ""
        except NotImplementedError as exc:
            outcome = "not_implemented"
            terminal_kind = "failed"
            terminal_payload = str(exc)
        except TranscriptionError as exc:
            outcome = "provider_error"
            terminal_kind = "failed"
            terminal_payload = self._transcription_error_text(settings, exc)
        except FileNotFoundError as exc:
            outcome = "missing_file"
            self._logger.exception("Transcription failed due to missing file path")
            terminal_kind = "failed"
            terminal_payload = (
                "Transcription failed: missing file path. "
                "Check input path and TEMP/TMP folder configuration. "
                f"({exc})"
            )
        except Exception as exc:
            initialization_failed = transcribe_started_at is None
            outcome = (
                "initialization_error" if initialization_failed else "unexpected_error"
            )
            self._logger.exception(
                "Failed to create transcriber"
                if initialization_failed
                else "Unexpected transcription failure"
            )
            terminal_kind = "failed"
            terminal_payload = (
                f"Transcriber initialization failed: {exc}"
                if initialization_failed
                else f"Unexpected transcription error: {exc}"
            )
        except BaseException as exc:
            # Last resort, and deliberately not re-raised. The terminal signal
            # below sits after the `finally`, so anything escaping this block
            # leaves the overlay in Processing with no error and no Retry --
            # for the rest of the session, since the job never resolves. A
            # `BaseException` here can only come from a callback that raises
            # one (CPython delivers KeyboardInterrupt to the main thread only,
            # and a SystemExit on a worker thread just ends the thread), so
            # reporting it is strictly better than letting it vanish into the
            # Future.
            outcome = "unexpected_error"
            self._logger.exception("Transcription worker raised %s", type(exc).__name__)
            terminal_kind = "failed"
            terminal_payload = (
                f"Unexpected transcription error: {type(exc).__name__}: {exc}"
            )
        finally:
            # The release used to be the last statement of this block,
            # with roughly forty lines of diagnostics in front of it:
            # three `getattr` property reads off a transcriber, a `len`,
            # a log call and the two hook clears. A raise from any of
            # them skipped `release()` -- the admission lock stranded for
            # the process lifetime, `_transcription_runtime_active()`
            # True forever -- and skipped the terminal signal below,
            # leaving the overlay in Processing with no error and no
            # Retry. The hooks are still cleared *before* the release,
            # because a close during release must not race a live cancel
            # hook; only the guarantee is new.
            try:
                if terminal_kind == "ready":
                    self._publish_final_transcript(job, terminal_payload)
                transcribe_elapsed_ms = (
                    round((time.perf_counter() - transcribe_started_at) * 1000)
                    if transcribe_started_at is not None
                    else 0
                )
                total_elapsed_ms = round(
                    (time.perf_counter() - worker_started_at) * 1000
                )
                load_elapsed_ms = self._runtime_load_inside_transcription_ms(
                    transcriber, runtime_start_ms_before
                )
                if load_elapsed_ms is not None:
                    transcribe_elapsed_ms = max(
                        0, transcribe_elapsed_ms - load_elapsed_ms
                    )
                runtime_device = str(getattr(transcriber, "runtime_device", "") or "")
                gpu_available = getattr(transcriber, "gpu_available", "")
                runtime_details = str(
                    getattr(transcriber, "runtime_details_text", "") or ""
                )
                result_chars = len(terminal_payload) if terminal_kind == "ready" else 0
                self._logger.info(
                    "transcription_timing engine=%s model=%s init_ms=%d "
                    "load_ms=%s transcribe_ms=%d total_ms=%d audio_bytes=%d "
                    "chars=%d outcome=%s runtime_device=%s gpu_available=%s "
                    "runtime_details=%s",
                    settings.engine,
                    self._selected_model_name(settings),
                    init_elapsed_ms,
                    "n/a" if load_elapsed_ms is None else load_elapsed_ms,
                    transcribe_elapsed_ms,
                    total_elapsed_ms,
                    len(wav_bytes),
                    result_chars,
                    outcome,
                    runtime_device or "n/a",
                    gpu_available if gpu_available != "" else "n/a",
                    runtime_details or "n/a",
                )
                if transcriber is not None:
                    # Clear the cancel hook and progress callback so they cannot
                    # leak into a cached transcriber's next request.  The closure
                    # captures ``request_token``; leaving it installed would let a
                    # later run surface stale progress or cancel state.
                    try:
                        self._set_transcriber_cancel_check(transcriber, None)
                    except BaseException:
                        self._logger.exception(
                            "Failed to clear transcriber cancel hook"
                        )
                    try:
                        self._set_transcriber_progress_callback(transcriber, None)
                    except BaseException:
                        self._logger.exception(
                            "Failed to clear transcriber progress hook"
                        )
            except BaseException:
                self._logger.exception("Transcription bookkeeping failed")
            finally:
                if runtime_lease is not None:
                    runtime_lease.release()

        # Cleanup, optional close, and runtime lease release must all complete
        # before the Qt thread is allowed to clear this job's active state.
        if self._shutdown_started:
            return
        if terminal_kind == "ready":
            self.transcription_ready.emit(request_token, terminal_payload)
        elif terminal_kind == "canceled":
            self.transcription_canceled.emit(request_token)
        else:
            self.transcription_failed.emit(request_token, terminal_payload)

    def _abort_stream_for_cleanup(
        self, transcriber
    ) -> concurrent.futures.Future[None] | None:
        if transcriber is None:
            return None
        try:
            if hasattr(transcriber, "abort_stream"):
                done = transcriber.abort_stream()
                if isinstance(done, concurrent.futures.Future):
                    return done
            else:
                transcriber.stop_stream()
        except BaseException:
            self._logger.debug("Aborting the streaming runtime failed", exc_info=True)
        return None

    def _await_stream_connect(self, job: _TranscriptionJob | None) -> bool:
        """Wait for an in-flight handshake before stopping the stream.

        Runs on the finalize worker, never the Qt thread. Stopping a provider
        whose `start_stream` has not returned yet is not a no-op: the stop is
        rejected because the session is not active *yet*, and the handshake then
        completes and publishes a socket nobody owns, which blocks every later
        dictation with "Streaming session already active". The wait is bounded
        so a provider that hangs cannot hang the finalize with it, and answers
        False when the bound ran out with the thread still running -- still
        connecting, or still handing the buffered audio over. The caller then
        abandons the session rather than stopping it beside that thread.
        """
        thread = getattr(job, "connect_thread", None) if job is not None else None
        if thread is None or not thread.is_alive():
            return True
        self._logger.info("Waiting for the streaming handshake before stopping it.")
        thread.join(timeout=STREAMING_CONNECT_JOIN_TIMEOUT_S)
        return not thread.is_alive()

    @staticmethod
    def _stream_handshake_outlived_the_stop_text() -> str:
        return (
            "The speech service was still connecting or still taking the "
            f"recorded audio {STREAMING_CONNECT_JOIN_TIMEOUT_S:g} s after the "
            "stop, so the transcript is incomplete."
        )

    def _raise_if_stream_finalize_canceled(self, job: _TranscriptionJob | None) -> None:
        if transcription_shutdown_requested() or (job is not None and job.aborting):
            failure_text = self._stream_failure_on_cancel(job)
            if failure_text is not None:
                raise TranscriptionError(failure_text)
            raise TranscriptionCanceled()

    def _finalize_stream_worker(
        self,
        request_token: int,
        transcriber,
        job: _TranscriptionJob | None = None,
    ) -> None:
        terminal_kind = "failed"
        terminal_payload = "Streaming session was not initialized."
        abort = transcriber is not None
        interrupt_connect = False
        if job is not None:
            job.runtime_transcriber = transcriber
        try:
            self._raise_if_stream_finalize_canceled(job)
            if transcriber is None:
                raise TranscriptionError("Streaming session was not initialized.")
            # A provider that outlived the join remains leased until the
            # handshake or buffered audio push returns, including on Cancel.
            interrupt_connect = not self._await_stream_connect(job)
            # A successful handshake can return after Cancel or Quit.
            # Do not start draining the provider in that case.
            self._raise_if_stream_finalize_canceled(job)
            connect_failure = self._stream_connect_failure_for(job)
            if connect_failure is not None and (
                not connect_failure.from_runtime_callback or interrupt_connect
            ):
                raise TranscriptionError(connect_failure.text)
            if interrupt_connect:
                raise TranscriptionError(
                    self._stream_handshake_outlived_the_stop_text()
                )
            stop_cancellable = getattr(transcriber, "stop_stream_cancellable", None)
            abort = False
            if job is not None and callable(stop_cancellable):
                text = stop_cancellable(lambda: job.aborting)
            else:
                text = transcriber.stop_stream()
            if job is not None and job.stream_incomplete_reason and not text.strip():
                raise TranscriptionError(job.stream_incomplete_reason)
            terminal_kind = "ready"
            terminal_payload = text
        except TranscriptionCanceled:
            terminal_kind = "canceled"
            terminal_payload = ""
        except IncompleteStreamError as exc:
            terminal_payload = str(exc)
            if job is not None and exc.partial_text.strip():
                job.stream_incomplete_reason = terminal_payload
                terminal_kind = "ready"
                terminal_payload = exc.partial_text
        except NotImplementedError as exc:
            terminal_payload = str(exc)
        except TranscriptionError as exc:
            terminal_payload = str(exc)
        except Exception as exc:
            self._logger.exception("Unexpected streaming finalization failure")
            terminal_payload = f"Unexpected streaming error: {exc}"
        except BaseException as exc:
            # Same last resort as `_transcribe_worker`, and worse here if it is
            # missing: the terminal signal sits after the `finally`, so an
            # escaping exception leaves `_streaming_recording` True and every
            # later hotkey press is refused with "Streaming transcript is still
            # finalizing" until Cancel or a restart. `stop_stream()` drains a
            # provider socket and runs its callbacks, so a callback raising a
            # BaseException reaches here.
            self._logger.exception("Streaming finalization raised a BaseException")
            terminal_payload = f"Unexpected streaming error: {exc}"
        finally:
            if terminal_kind == "ready":
                self._publish_final_transcript(job, terminal_payload)
            elif terminal_kind == "failed" and job is not None:
                # A failure outside the provider (for example a handshake
                # timeout) can also precede runtime cleanup and Qt delivery.
                cancellation = job.stream_audio_cancellation
                if cancellation is not None:
                    cancellation.record_provider_failure()
            if job is not None:
                self._release_stream_job_runtime(
                    job, abort=abort, interrupt_connect=interrupt_connect
                )
            elif abort:
                self._abort_stream_for_cleanup(transcriber)

        if self._shutdown_started:
            return
        if terminal_kind == "canceled" and job is not None:
            # A write can still fail independently before the abort starts
            # closing the socket, after the worker decided to stop.
            cancellation = job.stream_audio_cancellation
            if cancellation is not None and cancellation.socket_write_failed():
                terminal_kind = "failed"
                terminal_payload = _STREAM_WRITE_FAILURE_MESSAGE
        if terminal_kind == "ready":
            self.transcription_ready.emit(request_token, terminal_payload)
        elif terminal_kind == "canceled":
            self.transcription_canceled.emit(request_token)
        else:
            self.transcription_failed.emit(request_token, terminal_payload)

    def _publish_final_transcript(
        self, job: _TranscriptionJob | None, text: str
    ) -> None:
        """Expose ready text before runtime cleanup and the queued Qt delivery."""
        if job is not None:
            with self._transcription_result_lock:
                if not self._shutdown_started:
                    if text.strip():
                        job.final_text = text
                    elif job.mode != "streaming":
                        # Only a successful batch can reach this handoff. A
                        # blank response from the model took the failure path.
                        job.corrections_removed_all = True

    def _emit_stream_runtime_failure(self, token: object, error_text: str) -> None:
        """Report a streaming runtime failure of the session `token` names."""
        message = str(error_text or "Streaming failed.").strip()
        self.stream_runtime_failed.emit(token, message or "Streaming failed.")

    def _pending_streaming_job(self) -> _TranscriptionJob | None:
        """The in-flight finalize that owns the current streaming session."""
        if not self._stream_finalize_pending:
            return None
        job = self._jobs.get(self._active_request_token)
        if (
            job is not None
            and job.mode == "streaming"
            and job.connect_generation == self._stream_connect_generation
            and not job.aborting
            and not job.insertion_deferred
        ):
            return job
        return None

    def _current_streaming_partial_text(self) -> str:
        """Best-known transcript of the live streaming session.

        Shared by the abort and runtime-failure paths so the two cannot drift on
        which field wins; both must keep what was already transcribed.
        """
        return normalize_stream_text(
            self._stream_text_state.live_text
            or self._stream_text_state.last_partial_text
        )

    def _retire_published_stream_partial(self) -> str:
        """Take the last partial for the live token and close its handoff."""
        with self._transcription_result_lock:
            pending = self._published_stream_partial
            token = self._stream_session_token
            self._stream_session_token = None
            self._published_stream_partial = None
        if pending is not None and pending[0] is token:
            return normalize_stream_text(pending[1])
        return ""

    def _stop_active_capture(self) -> tuple[AudioCapture | None, bytes]:
        """Detach the capture and return it with the audio to persist and archive."""
        capture = self._audio_capture
        self._audio_capture = None
        self._cancel_audio_callback_watchdog(capture)
        if capture is None:
            return None, b""

        wav_bytes = b""
        try:
            # Not the user's stop: no backlog wait (`AudioCapture.stop`).
            wav_bytes = capture.stop(drain=False)
        except Exception:
            self._logger.exception("Failed to stop active audio capture")

        return capture, wav_bytes

    def _teardown_active_stream_runtime(self) -> tuple[AudioCapture | None, bytes, str]:
        """Return the stopped stream's capture, audio and queued partial."""
        self._stream_abort_requested = True
        self._cancel_active_stream_audio()
        capture_was_open = self._audio_capture is not None
        try:
            capture, wav_bytes = self._stop_active_capture()
            partial = self._retire_active_stream_runtime()
            return capture, wav_bytes, partial
        finally:
            if capture_was_open:
                self._recording_released_microphone()

    def _retire_active_stream_runtime(self, *, finalize: bool = False) -> str:
        partial = self._retire_published_stream_partial()
        transcriber = self._active_stream_transcriber
        runtime_lease = self._active_stream_runtime_lease
        self._active_stream_transcriber = None
        self._active_stream_runtime_lease = None
        if finalize:
            try:
                if transcriber is not None:
                    transcriber.stop_stream()
            except Exception:
                self._logger.exception("Failed to finalize active streaming runtime")
            finally:
                self._release_stream_runtime_when_idle(runtime_lease, None)
        elif runtime_lease is not None:
            self._abandon_leased_stream(runtime_lease)
        elif transcriber is not None:
            self._teardown_pending_stream_connect(transcriber)
        return partial

    def _cancel_active_stream_audio(self) -> None:
        cancellation = self._active_stream_audio_cancellation
        if cancellation is not None:
            cancellation.cancel()

    def _stream_audio_retired(self, generation: int) -> bool:
        return (
            transcription_shutdown_requested()
            or self._stream_abort_requested
            or generation != self._stream_connect_generation
        )

    def _on_stream_audio_chunk(self, chunk: bytes) -> None:
        """Called from the PortAudio callback thread — must be lightweight.

        Focus changes are handled by ``_focus_poll_timer`` on the Qt
        main thread; we intentionally avoid Win32 API calls here because
        the PortAudio real-time thread must not block on system calls.
        """
        generation = self._stream_connect_generation
        if self._audio_capture is None and self._stopping_capture is None:
            return
        if self._stream_chunk_error_reported:
            return

        transcriber = self._active_stream_transcriber
        if transcriber is None:
            return
        # While a remote provider is still shaking hands the stream cannot take
        # audio yet. Buffer instead of dropping: the microphone is deliberately
        # opened before the handshake finishes so the user can start talking
        # immediately.
        with self._stream_preconnect_lock:
            if self._stream_audio_retired(generation):
                return
            pending = self._stream_preconnect_chunks
            if pending is not None:
                buffered = sum(len(item) for item in pending)
                if buffered + len(chunk) <= STREAMING_PRECONNECT_BUFFER_MAX_BYTES:
                    pending.append(chunk)
                else:
                    # Keep the oldest audio so the first words still reach
                    # the provider. The full capture remains available to retry.
                    self._stream_preconnect_dropped = True
                return
        if self._stream_audio_retired(generation):
            return
        try:
            transcriber.push_audio_chunk(chunk)
        except Exception as exc:
            if self._stream_chunk_error_reported:
                return
            error_text = f"Streaming chunk push failed: {exc}"
            self._stream_chunk_error_reported = True
            self._stream_chunk_push_failure = error_text
            self._stream_abort_requested = True
            self._cancel_active_stream_audio()
            self._logger.exception("Failed to push streaming audio chunk")
            # This push went into `_active_stream_transcriber`, i.e. into the
            # session that is live right now, so the live session token is
            # its own.
            self._emit_stream_runtime_failure(self._stream_session_token, error_text)

    @staticmethod
    def _transcriber_identity(settings: AppSettings) -> _TranscriberIdentity:
        """Everything ``create_transcriber`` bakes into the runtime it builds.

        Two settings snapshots with an equal identity produce interchangeable
        transcribers, so a loaded runtime may be reused across them and a save
        that changes nothing here must not tear it down.

        The identity is built **per engine** and leaves every field the chosen
        engine does not read at its default. Listing all of them unconditionally
        was itself the defect this exists to prevent, one level up: pasting an
        Azure endpoint unloaded a multi-gigabyte local model that never reads it.

        ``language_mode`` is deliberately absent: every provider reads the
        language when a request or stream starts, so a language change only has
        to be applied to the existing runtime (see ``set_language_mode`` in
        ``_get_or_create_transcriber``). Keying on it would throw away a loaded
        local model -- several GB and seconds of load time -- for a setting the
        runtime does not depend on. The API key *value* likewise never enters
        ``AppSettings``; replacing one is handled by
        ``invalidate_transcriber_credentials``, while gaining or losing one
        shows up here as ``has_api_key``.
        """
        engine = settings.engine
        vocabulary = (
            getattr(settings, "custom_vocabulary", "")
            # An unrecognised engine falls back to the local path in
            # `create_transcriber`, which *does* pass the vocabulary on, so it
            # has to read it here too. `SettingsStore.load()` coerces an
            # unknown engine to `local`, so this is a latent inconsistency
            # rather than a reachable one -- but the fallback below is written
            # to survive an unknown engine, and this was the one field where
            # it did not. A remote engine reads it only where its provider
            # receives it (`supports_custom_vocabulary`, per model: Speechmatics'
            # Melia 1 has no custom dictionary).
            if engine == DEFAULT_ENGINE
            or engine not in _ENGINE_MODEL_FIELDS
            or supports_custom_vocabulary(
                engine, getattr(settings, _ENGINE_MODEL_FIELDS[engine], "")
            )
            else ""
        )
        if engine == DEFAULT_ENGINE or engine not in _ENGINE_MODEL_FIELDS:
            # `create_transcriber` falls back to the local path for an unknown
            # engine, so an unknown one must produce the local identity too.
            #
            # "local" is five different runtimes and they read different
            # settings, so the per-engine scoping above has to continue one
            # level down: listing every local field unconditionally made
            # Parakeet reload its 670 MB model when the user typed a
            # custom-vocabulary term that onnx-asr never receives. The
            # branches below mirror `_create_local_transcriber` exactly --
            # keep them in step. (The count is deliberately not written out
            # here: it was "ten" for two fields longer than it was true.)
            model_size = settings.model_size
            common = {
                "engine": engine,
                "model_size": model_size,
                "offline_mode": bool(getattr(settings, "offline_mode", False)),
                "model_dir": getattr(settings, "model_dir", ""),
            }
            if (
                model_size in LOCAL_ONNX_ASR_MODEL_SIZES
                or model_size in LOCAL_GRANITE_CTC_MODEL_SIZES
            ):
                # onnx-asr and the Granite CTC graph take nothing else, and
                # both are CPU-only, so the device policy never reaches them
                # either.
                return _TranscriberIdentity(**common)
            if model_size in LOCAL_NEMOTRON_MODEL_SIZES:
                return _TranscriberIdentity(
                    **common,
                    model_speech_detection_enabled=settings.model_speech_detection_enabled,
                    # The *resolved* provider order, not the raw policy: the
                    # factory passes `nemotron_provider_order(...)`, and ORT
                    # GenAI has no WebGPU provider, so `gpu`, `dml` and
                    # `webgpu` all map onto `("dml",)`. Keeping the raw string
                    # made switching the picker between two of them close the
                    # loaded 793 MB model and preload the identical runtime --
                    # exactly the needless reload this identity exists to
                    # prevent.
                    local_onnx_device=",".join(
                        nemotron_provider_order(
                            getattr(settings, "local_onnx_device", ""),
                            preferred_onnx_device(settings),
                        )
                    ),
                )
            if model_size in LOCAL_WEBGPU_MODEL_SIZES:
                return _TranscriberIdentity(
                    **common,
                    local_onnx_device=getattr(settings, "local_onnx_device", ""),
                    onnx_preferred_device=preferred_onnx_device(settings),
                    # Not a constructor argument, but it decides whether
                    # `_get_or_create_transcriber` caches this runtime at all.
                    keep_onnx_model_loaded=bool(
                        getattr(settings, "keep_onnx_model_loaded", False)
                    ),
                )
            return _TranscriberIdentity(
                **common,
                model_speech_detection_enabled=settings.model_speech_detection_enabled,
                custom_vocabulary=vocabulary,
            )
        custom_fields = (
            {
                "custom_endpoint": str(getattr(settings, "custom_endpoint", "") or ""),
                "custom_api_mode": str(getattr(settings, "custom_api_mode", "") or ""),
                "custom_key_command": str(
                    getattr(settings, "custom_key_command", "") or ""
                ),
            }
            if engine == "custom"
            else {}
        )
        return _TranscriberIdentity(
            engine=engine,
            custom_vocabulary=vocabulary,
            remote_model=str(getattr(settings, _ENGINE_MODEL_FIELDS[engine], "") or ""),
            azure_endpoint=(
                getattr(settings, "azure_endpoint", "") if engine == "azure" else ""
            ),
            # An engine that splits a long recording judges a part that came
            # back empty against the silence gate's threshold
            # (`transcribe_in_parts`); the others never read it.
            silence_gate_threshold=(
                float(
                    getattr(
                        settings,
                        "silence_gate_threshold",
                        DEFAULT_SILENCE_GATE_THRESHOLD,
                    )
                )
                if engine in REMOTE_BATCH_MAX_PART_SECONDS
                else 0.0
            ),
            remote_region=(
                str(getattr(settings, _ENGINE_REGION_FIELDS[engine], "") or "")
                if engine in _ENGINE_REGION_FIELDS
                else ""
            ),
            **custom_fields,
            # A key command is a credential source of its own: with one set,
            # the engine can run without a stored key.
            has_api_key=bool(getattr(settings, _ENGINE_KEY_FLAGS[engine], False))
            or bool(custom_fields.get("custom_key_command")),
            allow_insecure_key_storage=bool(
                getattr(settings, "allow_insecure_key_storage", False)
            ),
        )

    def _get_or_create_transcriber(self, settings: AppSettings):
        cache_key = self._transcriber_identity(settings)
        if cache_key.engine in _ENGINE_KEY_FLAGS:
            # The dialog publishes the committed mode to the shared secret
            # store even if a locked settings file prevents our reload. A
            # queued job's snapshot can also predate the save. Read the
            # revision before building so an intervening mode change retires
            # the client for the next lease even if the old mode returns.
            cache_key = cache_key._replace(
                insecure_fallback_revision=getattr(
                    self._secret_store, "insecure_fallback_revision", 0
                )
            )
        if (
            settings.engine == DEFAULT_ENGINE
            and settings.model_size in LOCAL_WEBGPU_MODEL_SIZES
            and not bool(getattr(settings, "keep_onnx_model_loaded", False))
        ):
            return create_transcriber(settings, secret_store=self._secret_store)
        with self._transcriber_cache_lock:
            if (
                self._transcriber_cache is None
                or self._transcriber_cache_key != cache_key
            ):
                # Evicted before it is closed, and before the replacement is
                # built. `create_transcriber` raises for a missing API key or
                # an absent model, and the closed runtime was then still
                # installed under its *old* key -- so switching back to the
                # previous settings handed that dead runtime to the next
                # dictation. The rule already held at
                # `_reset_transcriber_cache_locked` and
                # `_reset_resume_sensitive_transcriber_cache`; this was the
                # third site.
                stale = self._transcriber_cache
                self._transcriber_cache = None
                self._transcriber_cache_key = None
                self._close_cached_transcriber(stale)
                self._transcriber_cache = create_transcriber(
                    settings, secret_store=self._secret_store
                )
                self._transcriber_cache_key = cache_key
            # Apply the language of *this* job's settings snapshot. Acquisition
            # is serialized by the runtime lock, so a reused runtime can never
            # transcribe with a stale language. Every provider implements this
            # through ITranscriber; the lookup keeps duck-typed transcribers
            # (tests, future in-process adapters) working.
            apply_language = getattr(self._transcriber_cache, "set_language_mode", None)
            if callable(apply_language):
                apply_language(settings.language_mode)
            return self._transcriber_cache

    @QtCore.Slot(int, str)
    def _on_transcription_progress_result(
        self,
        request_token: int,
        detail: str,
    ) -> None:
        if self._shutdown_started:
            return
        if not self._is_foreground_transcription(request_token):
            return
        message = str(detail or "").strip()
        if not message:
            return
        self._overlay.set_state("Processing", message, compact=False)

    @QtCore.Slot(int, str)
    def _on_transcription_ready_result(self, request_token: int, text: str) -> None:
        if self._shutdown_started:
            return
        with self._overlay_batch():
            self._on_transcription_ready(text, request_token=request_token)

    def _on_transcription_ready(
        self,
        text: str,
        *,
        request_token: int | None = None,
    ) -> None:
        job: _TranscriptionJob | None = None
        if request_token is not None:
            job = self._jobs.get(request_token)
        session_mode = job.mode if job is not None else self._active_session_mode
        removed_all = job is not None and job.corrections_removed_all
        if not text.strip() and session_mode != "streaming" and not removed_all:
            self._on_transcription_failed(
                _EMPTY_MODEL_TRANSCRIPT_MESSAGE,
                request_token=request_token,
            )
            return
        if job is not None:
            # Qt has taken ownership from the worker's handoff.
            job.final_text = ""
            payload = self._request_audio_by_token.get(job.token)
            job.delivery_audio = payload[0] if payload is not None else b""
        if job is not None and not removed_all and job.needs_audio_for(text):
            # Before either road writes its History entry: the entry links it.
            self._keep_audio_of_a_delivery(job)
        if job is not None and job.stream_incomplete_reason:
            self.busy_overlay_error.emit(
                f"Streaming stopped before the transcript was complete: "
                f"{job.stream_incomplete_reason}"
            )
        if request_token is not None:
            if not self._is_foreground_transcription(request_token, job):
                # A newer recording owns the live session, or this job was asked
                # to stop. Keep the live session untouched and deliver this
                # queued result on its own (history and/or its own window).
                # Its delivery resolves a failure it was the retry of, as on
                # the foreground road.
                self._retire_retry_audio_delivered_by(request_token, job)
                if self._active_request_token == request_token:
                    self._active_request_token = None
                    self._last_transcribe_settings = None
                if removed_all and job is not None and not job.aborting:
                    self._mark_last_recording_completed(job, text)
                should_finish = self._handle_background_transcription_ready(job, text)
                if should_finish:
                    self._finish_transcription_job(request_token)
                return
            self._active_request_token = None
            self._retire_retry_audio_delivered_by(request_token, job)

        job_partial = ""
        if job is not None and job.mode == "streaming":
            job.seal_stream_partial()
            # This foreground delivery owns the history write below.
            job_partial, job.stashed_partial = job.stashed_partial, ""
        self._finish_transcription_job(request_token)
        # A batch result with a job may join the deferred results bound for
        # its own window: the flush below holds that group back instead of
        # pasting it, and the result is appended to it further down, so the
        # whole group goes out as one paste. A second paste right after the
        # first, inside the same call, overwrote a clipboard the target may
        # not have read yet.
        joins_paste_queue = (
            job is not None and job.mode != "streaming" and bool(text.strip())
        )
        hold_key = (
            self._paste_group_key(
                job, single_group=self._insert_target_is_current_window()
            )
            if joins_paste_queue
            else None
        )
        # A foreground result is about to claim the overlay. A deferred insert
        # that fails inside this flush must therefore not paint an Error state
        # that is overwritten a few statements later — it would flash and be
        # gone. Its notification still fires, so the failure is never silent.
        self._foreground_delivery_pending = True
        try:
            self._flush_deferred_background_results(hold_key=hold_key)
        finally:
            self._foreground_delivery_pending = False

        target_handle = (
            job.target_handle if job is not None else self._target_window_handle
        )
        target_signature = (
            job.target_signature if job is not None else self._target_focus_signature
        )
        target_handle, target_signature = self._resolve_insert_target(
            target_handle, target_signature
        )

        self._focus_poll_timer.stop()
        self._streaming_recording = False
        stream_settings = self._active_stream_settings
        self._active_stream_transcriber = None
        self._active_stream_settings = None
        self._stream_abort_requested = False
        self._stream_insert_failures = 0
        if not text.strip() and session_mode == "streaming":
            # The third road to a wiped streaming transcript. An explicit
            # abort and a dying stream runtime both rescue the live text
            # before the reset below wipes it; a finalize that returned
            # nothing did not, so the overlay said "No speech detected",
            # history got no entry and Copy had nothing -- the dictation
            # survived only as the part already pasted into the document.
            # Both AssemblyAI and Deepgram can return an empty string from
            # `stop_stream` after a socket problem, which is exactly when the
            # live text is the only copy left. A session that really said
            # nothing has no live text either, so it still reports that.
            # Already normalized, so no strip is needed. The branch exists for
            # the log line: a session that really said nothing must not report
            # "keeping the live transcript (0 chars)".
            rescued = (
                self._retire_published_stream_partial()
                or job_partial
                or self._current_streaming_partial_text()
            )
            if rescued:
                self._logger.info(
                    "streaming_finalize_empty: keeping the live transcript (%d chars).",
                    len(rescued),
                )
                text = rescued

        # A session with no text leaves the previous Copy, Edit and re-paste
        # target available.
        if not text.strip():
            self._mark_last_recording_completed(job, text)
            self._overlay.set_state(
                "Done",
                _ALL_TEXT_REMOVED_MESSAGE if removed_all else "No speech detected.",
            )
            self._reveal_overlay_result(is_error=False)
            self._last_transcribe_settings = None
            self._reset_streaming_state()
            return

        used_settings = (
            job.settings
            if job is not None
            else self._last_transcribe_settings or stream_settings or self._settings
        )
        history_entry = self._append_transcript_history(
            text,
            used_settings,
            session_mode,
            source_recording_id=(job.source_recording_id if job is not None else None),
            source_audio_path=(job.source_audio_path if job is not None else ""),
        )
        created_at = job.created_at if job is not None else datetime.now().astimezone()
        self._set_last_transcript(text, history_entry, created_at=created_at)
        self._shown_transcript_token = job.token if job is not None else None
        self._after_the_history_write(job, history_entry)

        if (
            joins_paste_queue
            and session_mode != "streaming"
            and (
                self._deferred_paste_group_exists(hold_key)
                or self._paste_pace_wait_s() > 0
            )
        ):
            self._deliver_foreground_through_paste_queue(job, text, history_entry)
            return

        if session_mode == "streaming":
            committed = self._stream_text_state.committed_text
            nothing_inserted = not committed
            final_insertion, final_text = self._stream_text_state.finalize_append_only(
                text
            )
            tail_waits_for_paste = (
                not nothing_inserted
                and self._stream_insert_ambiguous
                and self._paste_pace_wait_s() > 0.0
            )
            if (
                final_insertion
                and job is not None
                and (
                    tail_waits_for_paste
                    or (
                        nothing_inserted
                        and (
                            self._earlier_result_waits_for(
                                job.target_handle, before=job.token
                            )
                            or self._paste_pace_wait_s() > 0.0
                        )
                    )
                )
            ):
                job.stream_prefix = committed
                # A whole stream result follows earlier results for its
                # window, like a batch result. A tail also waits when this
                # stream's own prior send may still read a live append.
                self._deliver_foreground_through_paste_queue(
                    job,
                    final_insertion,
                    history_entry,
                    shown=final_text,
                    stream_tail_for=text if tail_waits_for_paste else "",
                )
                return
            # Ordinary live appends advance with the locked prefix. A tail
            # that follows those appends can go directly to the same field.
            if final_insertion and not self._insert_text_at_target(
                final_insertion,
                restore_focus=True,
                target_handle=target_handle,
                target_signature=target_signature,
                # The tail belongs to this dictation's entry.
                text_entry=history_entry,
                stream_append=_StreamAppend(committed, text) if committed else None,
                created_at=created_at,
            ):
                if self._last_insert_may_have_pasted:
                    self._shown_transcript_row = self._record_undelivered_insert(
                        text,
                        may_have_pasted=True,
                        created_at=created_at,
                        history_entry=history_entry,
                    )
                elif self._last_insert_offered:
                    append = self._insert_action_append
                    if append is None:
                        self._insert_action_fallback_result = self._shown_repaste_result
                    else:
                        self._shown_append_delivery = append.delivery
                self._reveal_overlay_result(is_error=True)
                self._mark_last_recording_completed(job, text, delivered=False)
                self._last_transcribe_settings = None
                self._reset_streaming_state()
                return
            self._show_transcription_result(job, final_text)
            if self._settings.keep_transcript_in_clipboard:
                paste = (
                    getattr(self._text_inserter, "last_kept_paste", None)
                    if final_insertion
                    else self._stream_kept_paste
                )
                self._retain_stream_text(text, history_entry, paste)
        else:
            if not self._insert_text_at_target(
                text,
                restore_focus=True,
                target_handle=target_handle,
                target_signature=target_signature,
                text_entry=history_entry,
                created_at=created_at,
                recorded_after_paste=(
                    job.recorded_after_paste if job is not None else None
                ),
            ):
                # The Error with its Insert is replaced by the next
                # recording; the row keeps the transcript visible after that.
                offered = self._last_insert_offered
                entry = self._record_undelivered_insert(
                    text,
                    may_have_pasted=self._last_insert_may_have_pasted,
                    created_at=created_at,
                    history_entry=history_entry,
                    fallback_result=self._shown_repaste_result,
                )
                if offered and entry is not None:
                    self._insert_action_rows = (entry,)
                self._shown_transcript_row = entry
                self._reveal_overlay_result(is_error=True)
                self._mark_last_recording_completed(job, text, delivered=False)
                self._last_transcribe_settings = None
                self._reset_streaming_state()
                return

            self._overlay.set_state("Done", text)
            self._check_paste_target(
                self._paste_check(
                    text,
                    history_entry,
                    created_at=created_at,
                    identity="The transcript was",
                    background=False,
                    owns_shown_result=True,
                    fallback_result=self._shown_repaste_result,
                )
            )

        # Bring the (possibly floating/hidden) overlay forward so the finished
        # transcript is actually visible for a quick confirmation.
        self._reveal_overlay_result(is_error=bool(job and job.stream_incomplete_reason))
        if session_mode != "streaming" and self._settings.keep_transcript_in_clipboard:
            if hasattr(self._text_inserter, "last_kept_paste"):
                # The paste already kept its text. Remember only a verified
                # clipboard sequence, which a second copy would invalidate.
                self._retain_stream_text(
                    text, history_entry, self._text_inserter.last_kept_paste
                )
            else:
                copy_text(text)
        self._mark_last_recording_completed(job, text)
        self._last_transcribe_settings = None
        self._reset_streaming_state()

    def _deliver_foreground_through_paste_queue(
        self,
        job: _TranscriptionJob,
        text: str,
        history_entry: TranscriptHistoryEntry | None,
        *,
        shown: str | None = None,
        stream_tail_for: str = "",
    ) -> None:
        """Show a foreground result now and paste it with the paste queue.

        Taken when deferred results for the same window are waiting, or when
        the previous paste's restore window is still open. Everything the
        user sees happens now -- Done with this result, the history entry,
        Copy/Edit on it -- and only the paste joins the queue: one paste with
        the waiting results, at once or at the end of the window. A failed
        joined paste takes the coalesced queue paste's road
        (`_report_background_insertion_failure`): the Error shows, copies and
        offers Insert for the joined text, and Edit refuses.

        `keep_transcript_in_clipboard` is not applied separately here: the
        paste itself skips the restore then, so the clipboard ends up with
        the text that was pasted, the joined one when others went with it.

        For a stream, ``shown`` is the final transcript. A tail behind
        a possibly delivered prefix waits here too, but is always sent
        separately, with the normal streaming recovery and edit rules.
        """
        job.history_entry = history_entry
        job.stream_tail_for = stream_tail_for
        if stream_tail_for:
            job.stream_prefix_kept_paste = self._stream_kept_paste
        job.insertion_deferred = True
        # A foreground result waits for nothing but the restore window: a
        # transcription started meanwhile must not hold it back.
        job.paste_paced = True
        self._jobs[job.token] = job
        self._deferred_background_results.append((job, text))
        self._show_transcription_result(job, text if shown is None else shown)
        self._reveal_overlay_result(is_error=bool(job.stream_incomplete_reason))
        self._mark_last_recording_completed(job, stream_tail_for or text)
        self._last_transcribe_settings = None
        self._reset_streaming_state()
        self._flush_deferred_background_results()

    def _show_transcription_result(
        self, job: _TranscriptionJob | None, text: str
    ) -> None:
        if job is not None and job.stream_incomplete_reason:
            self._overlay.set_state(
                "Error",
                f"Streaming stopped early. Partial transcript: {text}",
                error_action=OVERLAY_ERROR_ACTION_NONE,
            )
        else:
            self._overlay.set_state("Done", text)

    # -- Paste pace -----------------------------------------------------------

    @staticmethod
    def _paste_group_key(
        job: _TranscriptionJob, *, single_group: bool
    ) -> tuple[object, object]:
        """The window a deferred result is pasted into, as the coalescing key.

        With current-window insertion every result goes to the same (current)
        target, so one key covers them all.
        """
        if single_group:
            return (None, None)
        return (job.target_handle, job.target_signature)

    def _deferred_paste_group_exists(self, key: tuple[object, object] | None) -> bool:
        if key is None:
            return False
        single_group = self._insert_target_is_current_window()
        return any(
            self._paste_group_key(job, single_group=single_group) == key
            for job, _text in self._deferred_background_results
        )

    def _paste_pace_wait_s(self) -> float:
        """Seconds until the previous paste's clipboard-restore window ends.

        Read from the inserter, which knows when its last SendInput keystroke
        went out (`TextInserter.paste_pace_remaining_s`), rather than from a
        second clock here. 0.0 when it cannot say: an inserter without the
        method, one that raised, or an answer that is not a finite positive
        number -- pacing is a guard on top of the paste, never a reason to
        hold one back for good.
        """
        reader = getattr(self._text_inserter, "paste_pace_remaining_s", None)
        if not callable(reader):
            return 0.0
        try:
            remaining = float(reader())
        except Exception:
            self._logger.exception("Could not read the paste pace")
            return 0.0
        if not math.isfinite(remaining) or remaining <= 0.0:
            return 0.0
        return remaining

    @QtCore.Slot()
    def _on_paste_pace_timeout(self) -> None:
        """The restore window ended: paste what the pace held back.

        Held results first, in token order, then a re-paste the user asked
        for meanwhile -- which the flush's own paste may hold again for one
        more window.
        """
        self._paste_pace_timer.stop()
        if self._shutdown_started:
            return
        with self._overlay_batch():
            self._flush_deferred_background_results()
            self._run_pending_repaste()

    def _run_pending_repaste(self) -> None:
        pending = self._pending_repaste
        if pending is None:
            return
        if pending.after_stream and self._stream_still_delivering():
            # The pace timer ran for another paste; this one waits for the
            # stream's end (`_reset_streaming_state` lets it go).
            return
        self._pending_repaste = None
        text = pending.text
        display_entry = pending.display_entry
        undelivered = pending.undelivered
        offer_rows = pending.offer_rows
        requested = undelivered or offer_rows
        if requested:
            # Apply the same dismissal and edit decisions to F10 and Insert.
            still_waiting = self._still_insertable(requested)
            if not still_waiting:
                self._logger.info("repaste_dropped reason=rows_gone")
                self.show_overlay_error(
                    "The waiting transcripts were dismissed or inserted in the "
                    "meantime, so nothing was inserted.",
                    about_insert=True,
                )
                return
            text = _join_transcripts([row.text for row in still_waiting])
            if undelivered:
                display_entry = (
                    still_waiting[0].history_entry if len(still_waiting) == 1 else None
                )
                undelivered = still_waiting
            else:
                offer_rows = still_waiting
        if pending.rowless_offer_revision is not None:
            if (
                pending.rowless_offer_revision != self._insert_offer_revision
                or not self._insert_action_text
                or self._insert_offer_may_have_pasted
            ):
                self.show_overlay_error(
                    "The original Insert offer is no longer available. "
                    "Nothing was inserted.",
                    about_insert=True,
                )
                return
            text = self._insert_action_text
        self._repaste(
            text,
            display_entry=display_entry,
            undelivered=undelivered,
            offer_rows=offer_rows,
            whole_entry=pending.whole_entry,
            whole_delivery=pending.whole_delivery,
            fallback_result=pending.fallback_result,
            rowless_offer_revision=pending.rowless_offer_revision,
            announce_hold=not pending.after_stream,
            displaced_focus=pending.displaced_focus,
            created_at=pending.created_at,
        )

    def _handle_background_transcription_ready(
        self,
        job: _TranscriptionJob | None,
        text: str,
    ) -> bool:
        """Deliver a queued/canceled result while a newer session is active.

        The transcript is always saved to history (a finished transcription is
        never discarded). It is additionally inserted into the window that was
        focused when it was recorded only when the job's delivery is "insert"
        and it is a batch job. Streaming jobs already inserted their text live,
        and history-only / canceled jobs are not re-inserted. The live overlay
        state is left untouched for the active session.
        """
        if job is None:
            return True
        if not text.strip():
            job.seal_stream_partial()
            # The stash stays set, so `_finish_transcription_job` writes it.
            return True
        job.stashed_partial = ""
        job.history_entry = self._append_transcript_history(
            text,
            job.settings,
            job.mode,
            source_recording_id=job.source_recording_id,
            source_audio_path=job.source_audio_path,
        )
        self._after_the_history_write(job, job.history_entry)
        # The job's own recording is done with, as on the foreground road:
        # keyed by its id, so a newer recording in the slot is left alone,
        # and skipped for bytes the store never received. Unmarked, the
        # state file said "transcribing" for a transcript already in
        # history, and with `save_last_wav` off the audio stayed on disk
        # (the wave-17 concurrency lens, on the real store). Two exceptions:
        # a canceled job's late result keeps the cancel's mark -- the user's
        # decision, and the audio it keeps reachable for Import -- and a
        # transcript the history write refused is kept as audio, since with
        # `save_last_wav` off the completion mark deletes the only copy left.
        if job.history_entry is not None and not job.aborting:
            self._mark_last_recording_completed(job, text)
        if (
            not self._shutdown_started
            and job.background_delivery == CONCURRENT_TRANSCRIPTION_MODE_INSERT
            and job.mode != "streaming"
        ):
            if self._should_defer_background_insertion(job=job):
                job.insertion_deferred = True
                self._deferred_background_results.append((job, text))
                self._update_queue_overlay()
                self._logger.info(
                    "Deferred background transcription insertion until the "
                    "active recording stops. token=%s engine=%s model=%s",
                    job.token,
                    job.engine,
                    job.model,
                )
                return False
            # Through the deferred queue rather than a paste of its own: the
            # flush delivers it at once unless the previous paste's restore
            # window is still open, and then holds it back and joins it with
            # whatever else arrives for the same window. The flush finishes
            # the job itself, so the caller must not.
            job.insertion_deferred = True
            self._deferred_background_results.append((job, text))
            self._flush_deferred_background_results()
            return False
        if job.history_refused and not self._shutdown_started:
            # History-only results, including a late finish after Cancel,
            # must never join a later paste. Offer an explicit copy instead.
            self._offer_unsaved_background_copy(job, text)
        return True

    def _offer_unsaved_background_copy(self, job: _TranscriptionJob, text: str) -> None:
        self._unsaved_background_results.add(job.token)
        self.unsaved_background_result.emit(job.token, text)

    def dismiss_unsaved_background_result(self, token: int) -> None:
        self._unsaved_background_results.discard(token)

    def _should_defer_background_insertion(
        self,
        *,
        ignore_active_transcription: bool = False,
        job: _TranscriptionJob | None = None,
    ) -> bool:
        """Whether a completed background result must wait before insertion.

        An in-progress recording start/stop is always a hard blocker. An
        active capture normally is too — except with
        ``immediate_background_insert`` when the finished job targets the
        window that is already in the foreground: pasting there is exactly
        what the user is dictating into and requires no focus steal (see
        ``_can_insert_during_active_recording``). An in-flight foreground
        transcription normally also defers background inserts so the live
        session stays coherent -- unless it is a retry, an older recording's
        text and not that session (``_TranscriptionJob.is_retry``; a token
        naming no registered job still defers) -- but an explicit user cancel
        passes ``ignore_active_transcription=True`` to deliver already-completed
        results immediately — each targets its own captured window, and
        delivering the older result now keeps token order intact — instead of
        leaving them stuck (looking "deleted") behind a transcription that can
        take a minute. With ``immediate_background_insert`` enabled, a running
        transcription never defers either: a finished queued result is
        inserted as soon as it completes. Jobs run serially on the single
        worker, so results still arrive (and insert) in token order.
        """
        if self._recording_start_in_progress or self._recording_stop_in_progress:
            return True
        if self._audio_capture is not None:
            return not self._can_insert_during_active_recording(job)
        if ignore_active_transcription:
            return False
        if bool(getattr(self._settings, "immediate_background_insert", False)):
            return False
        if self._active_request_token is None:
            return False
        # A retry holding the token is an older recording's text, not the live
        # session this wait keeps coherent: a result that finishes meanwhile
        # pastes at once instead of waiting for it, which with a local model
        # takes minutes. The retry pastes when it is done.
        active = self._jobs.get(self._active_request_token)
        return not (active is not None and active.is_retry)

    def _can_insert_during_active_recording(
        self,
        job: _TranscriptionJob | None,
    ) -> bool:
        """Whether a finished queued result may paste while a capture runs.

        During a streaming recording only an earlier result for the stream's
        own window, ahead of the stream's first live insert
        (`_stream_lets_earlier_result_go_first`); otherwise live inserts
        write at the caret and a focus change suspends them. During a batch
        recording it requires ``immediate_background_insert``, and then the
        microphone does not care about a paste, the new recording's own
        target was already snapshotted at its start, and focus is restored to
        the finished job's window like in any other delivery. The historical
        failures around inserting near a hotkey press were the held-modifier
        Ctrl+V corruption, which the inserter's modifier-release wait fixed.
        """
        if job is None:
            return False
        if self._streaming_recording:
            return self._stream_lets_earlier_result_go_first(job)
        return bool(getattr(self._settings, "immediate_background_insert", False))

    def _stream_lets_earlier_result_go_first(self, job: _TranscriptionJob) -> bool:
        """Whether an earlier result may paste during a streaming capture.

        Only one for the stream's own window, and only while nothing of the
        stream is in the document (`committed_text` empty) and its window is
        in front: the result then lands where the stream will continue, in
        recording order (owner's rule 2026-10-09), and no focus is taken
        from a window the user switched to. Every other result waits for the
        stream to end, as before. The stream holds its own live inserts
        meanwhile (`_stream_live_insert_held`), independent of
        ``immediate_background_insert``.
        """
        return (
            not self._stream_text_state.committed_text
            and not self._stream_abort_requested
            and self._same_order_window(job.target_handle, self._target_window_handle)
            and self._is_stream_target_active()
        )

    def _same_order_window(self, handle: int | None, other: int | None) -> bool:
        """Whether two results go to one window, as far as their order goes.

        By the top-level window, not the coalescing key's focus and caret: a
        second text field of the same window is the same window to the
        user. With `current_window` insertion every result goes to whatever
        has the focus when it is pasted, so all of them count as one.
        """
        return self._insert_target_is_current_window() or handle == other

    def _repaste_shares_stream_window(self, signature: FocusSignature | None) -> bool:
        """Whether a re-paste now would go into the streaming dictation's
        window, by the top-level window as the order rule counts it.

        An unknown answer -- no foreground, no stream target -- counts as
        yes: holding a paste until the stream ends costs a moment, landing it
        inside the streamed words costs the user a cleanup.
        """
        current = signature[0] if signature else None
        stream_window = self._target_window_handle
        if not current or not stream_window:
            return True
        return self._same_order_window(current, stream_window)

    def _earlier_result_waits_for(
        self, handle: int | None, *, before: int | None = None
    ) -> bool:
        """Whether a result for window ``handle`` is still to be pasted.

        Jobs older than token ``before`` -- every job during a capture,
        whose own job does not exist until it stops -- that will paste
        their result: an insert delivery that was not stopped, and not a
        streaming finalize (its words went in live) unless it waits in the
        paste queue (`insertion_deferred`: nothing of it was inserted live,
        so it is pasted like a batch result). Transcribing, or done and held
        in the paste queue: both are still to come. One that fails, is
        stopped or is delivered to history leaves `_jobs` or stops
        matching, and holds nothing back any more.
        """
        return any(
            (before is None or job.token < before)
            and not job.aborting
            and (job.mode != "streaming" or job.insertion_deferred)
            and job.background_delivery == CONCURRENT_TRANSCRIPTION_MODE_INSERT
            and self._same_order_window(job.target_handle, handle)
            for job in self._jobs.values()
        )

    def _stream_live_insert_held(self) -> bool:
        """Whether the streaming dictation's next live insert must wait.

        Order per target window (owner's rule 2026-10-09): a batch result
        recorded before this dictation and still to be pasted into its window
        goes first, so the live words wait for it; when it is already done
        it is given the chance to go now
        (`_stream_lets_earlier_result_go_first`). An earlier result for
        another window holds nothing.
        The first live insert also waits for the previous paste's restore
        window (`_paste_pace_wait_s`): right behind the earlier result's
        paste it would overwrite a clipboard the window may read late. The
        words are not lost: `live_text` stays current and the next allowed
        insert, or the finalize, carries them.
        """
        handle = self._target_window_handle
        if self._deferred_background_results and self._earlier_result_waits_for(handle):
            self._flush_deferred_background_results()
        waits_for_paste = (
            self._stream_waits_for_paste_pace or self._stream_insert_ambiguous
        )
        pace_is_open = (
            not self._stream_text_state.committed_text or waits_for_paste
        ) and self._paste_pace_wait_s() > 0.0
        if waits_for_paste and not pace_is_open:
            self._stream_waits_for_paste_pace = False
            self._stream_insert_ambiguous = False
        held = self._earlier_result_waits_for(handle) or pace_is_open
        if held != self._stream_insert_held:
            self._stream_insert_held = held
            self._logger.info(
                "streaming_insertion_%s",
                "held: an earlier result or its paste comes first"
                if held
                else "released",
            )
        return held

    def _insert_target_is_current_window(self) -> bool:
        return (
            str(getattr(self._settings, "insert_target", DEFAULT_INSERT_TARGET))
            == INSERT_TARGET_CURRENT_WINDOW
        )

    def _resolve_insert_target(
        self,
        handle: int | None,
        signature: FocusSignature | None,
    ) -> tuple[int | None, FocusSignature | None]:
        """Apply the insert_target setting to a job's captured target.

        With ``current_window`` the transcript goes to whatever is focused at
        insert time; the recording-start snapshot stays the fallback when the
        current focus cannot be read.
        """
        if not self._insert_target_is_current_window():
            return handle, signature
        current_handle, current_signature = self._current_insert_target()
        if current_handle:
            return current_handle, current_signature
        return handle, signature

    def _current_insert_target(self) -> tuple[int | None, FocusSignature | None]:
        current_signature = self._current_focus_signature()
        current_handle = (
            current_signature[0] if current_signature is not None else None
        ) or self._current_foreground_window()
        return current_handle, current_signature

    def _retain_stream_text(
        self,
        text: str,
        entry: TranscriptHistoryEntry | None,
        paste: KeptPaste | None,
    ) -> None:
        if paste is None or not self._settings.keep_transcript_in_clipboard:
            return
        self._retained_stream = (entry, paste) if entry is not None else None
        self._text_inserter.keep_full_transcript(text, paste)

    def _insert_paced_stream_tail(self, job: _TranscriptionJob, tail: str) -> bool:
        """Finish a live paste without treating its suffix as a new result.

        A failed append has the same spaced Insert offer as an immediate
        stream tail. Delayed checks and recovery rows carry the original
        prefix, so they can never turn that suffix into the whole edit.
        """
        owns_overlay = (
            self._shown_transcript_token == job.token
            and not self._overlay_session_active()
            and not self._foreground_delivery_pending
        )
        handle, signature = self._resolve_insert_target(
            job.target_handle, job.target_signature
        )
        append = _StreamAppend(job.stream_prefix, job.stream_tail_for)
        inserted = self._insert_text_at_target(
            tail,
            stream_append=append,
            restore_focus=True,
            copy_on_error=False,
            show_overlay_error=owns_overlay,
            target_handle=handle,
            target_signature=signature,
            text_entry=job.history_entry,
            created_at=job.created_at,
            recorded_after_paste=job.recorded_after_paste,
        )
        if not inserted:
            ambiguous = self._last_insert_may_have_pasted
            if ambiguous or not owns_overlay:
                # A possibly sent paste must block F10 by identity. A
                # definite failure behind a newer overlay has no Insert
                # offer, so its row is the only manual recovery.
                row = self._record_undelivered_insert(
                    append.whole if ambiguous else tail,
                    may_have_pasted=ambiguous,
                    created_at=job.created_at,
                    history_entry=job.history_entry,
                    stream_append=None if ambiguous else append,
                    fallback_result=(
                        self._shown_repaste_result
                        if self._shown_transcript_token == job.token
                        else _RepasteResult()
                    ),
                )
                if self._shown_transcript_token == job.token:
                    self._shown_transcript_row = row
            if owns_overlay:
                if self._last_insert_offered:
                    self._shown_append_delivery = append.delivery
                self._reveal_overlay_result(is_error=True)
            else:
                self.background_insertion_failed.emit(
                    f"End of streaming transcript: {self._last_insert_error_text}"
                )
            return owns_overlay
        self._transcript_delivery_revision += 1
        self._delivered_after_shown = (job.stream_tail_for, job.history_entry)
        self._delivered_created_at = job.created_at
        self._delivered_append_delivery = append.delivery
        if self._shown_transcript_token == job.token:
            self._shown_append_delivery = append.delivery
            self._delivered_repaste_result = self._shown_repaste_result
        else:
            self._delivered_repaste_result = _RepasteResult()
        self._check_paste_target(
            self._paste_check(
                tail,
                job.history_entry,
                created_at=job.created_at,
                identity="The end of the streaming transcript was",
                background=not owns_overlay,
                owns_shown_result=owns_overlay,
                stream_append=append,
                fallback_result=self._delivered_repaste_result,
            )
        )
        self._retain_stream_text(
            job.stream_tail_for,
            job.history_entry,
            getattr(self._text_inserter, "last_kept_paste", None),
        )
        return False

    def _insert_background_transcription(
        self,
        job: _TranscriptionJob,
        text: str,
        *,
        job_count: int = 1,
        parts: Sequence[tuple[TranscriptHistoryEntry | None, str]] = (),
        recorded_after_paste: int | None = None,
    ) -> tuple[bool, bool]:
        """Paste one delivered background transcript.

        Returns ``(inserted, claimed_overlay)``. The second half is what a
        caller that writes its own overlay state afterwards needs: a failure
        here paints an Error carrying the transcript and the Insert action, and
        overwriting it a statement later leaves the text in history alone.
        ``parts`` are a coalesced paste's results with their entries, which a
        row for it keeps (`_UndeliveredInsert.parts`), and
        ``recorded_after_paste`` its newest job's (default: ``job``'s own).
        """
        target_handle, target_signature = self._resolve_insert_target(
            job.target_handle, job.target_signature
        )
        inserted = self._insert_text_at_target(
            text,
            restore_focus=True,
            copy_on_error=False,
            target_handle=target_handle,
            target_signature=target_signature,
            show_overlay_error=False,
            recorded_after_paste=(
                job.recorded_after_paste
                if recorded_after_paste is None
                else recorded_after_paste
            ),
        )
        if inserted:
            if job_count == 1:
                self._retain_stream_text(
                    text,
                    job.history_entry,
                    getattr(self._text_inserter, "last_kept_paste", None),
                )
            # The last text that reached a window, which the re-paste pastes
            # while the overlay keeps showing the foreground transcript. A
            # coalesced paste delivered its joined text and has no single
            # history entry.
            self._transcript_delivery_revision += 1
            self._delivered_append_delivery = None
            self._delivered_after_shown = (
                text,
                job.history_entry if job_count == 1 else None,
            )
            self._delivered_created_at = job.created_at
            owns_shown_result = (
                job_count == 1 and self._shown_transcript_token == job.token
            )
            self._delivered_repaste_result = (
                self._shown_repaste_result if owns_shown_result else _RepasteResult()
            )
            self._check_paste_target(
                self._paste_check(
                    text,
                    job.history_entry if job_count == 1 else None,
                    created_at=job.created_at,
                    identity=self._queued_paste_identity(job, job_count),
                    background=True,
                    owns_shown_result=owns_shown_result,
                    can_claim_idle=not owns_shown_result,
                    parts=parts,
                    fallback_result=self._delivered_repaste_result,
                )
            )
            return True, False
        claimed = self._report_background_insertion_failure(
            job,
            text,
            job_count=job_count,
            parts=parts,
        )
        return False, claimed

    def _queued_paste_identity(self, job: _TranscriptionJob, job_count: int) -> str:
        """The subject of a queued paste's report, with its own verb."""
        if job_count > 1:
            return f"{job_count} queued transcriptions were"
        return f"{self._job_identity(job)} was"

    def _report_background_insertion_failure(
        self,
        job: _TranscriptionJob,
        text: str,
        *,
        job_count: int = 1,
        parts: Sequence[tuple[TranscriptHistoryEntry | None, str]] = (),
    ) -> bool:
        """Surface a queued transcript that was produced but not pasted.

        The transcription itself succeeded, but silence is indistinguishable from a
        successful insert, which is exactly how a transcript goes missing
        unnoticed. Report it the same way a failed background transcription is
        reported: always a tray notification, plus the overlay when no live
        session owns it.
        """
        self._logger.warning(
            "background_insertion_failed token=%s mode=%s engine=%s model=%s jobs=%d",
            job.token,
            job.mode,
            job.engine,
            job.model,
            job_count,
        )
        identity = self._queued_paste_identity(job, job_count)
        # The same distinction the foreground path makes: two failure paths
        # run *after* the paste keystroke, so the text is probably already
        # in the document. Claiming it "could not be inserted" and offering
        # an Insert button then pastes it a second time -- the duplicate
        # paste this class of bug keeps producing.
        may_have_pasted = bool(self._last_insert_may_have_pasted)
        if may_have_pasted:
            # `identity` already ends in its own verb ("... was" / "... were").
            message = (
                f"{identity} inserted, but the clipboard could not be "
                "restored afterwards. Check the target window before "
                "inserting it again."
            )
        else:
            message = f"{identity} transcribed but could not be inserted."
        # Listed until it is inserted or dismissed, whatever arrives after
        # it: the overlay's single offer below is replaced by the next
        # failure and the next recording, and is not painted at all while a
        # session owns the overlay.
        entry = self._record_undelivered_insert(
            text,
            may_have_pasted=may_have_pasted,
            created_at=job.created_at,
            history_entry=job.history_entry if job_count == 1 else None,
            parts=parts,
            fallback_result=(
                self._shown_repaste_result
                if job_count == 1 and self._shown_transcript_token == job.token
                else None
            ),
        )
        if entry is not None and entry.saved_in_history:
            message += " The text is saved in history."
        hint = self._undelivered_hint()
        if hint:
            message = f"{message} {hint}"
        self.background_insertion_failed.emit(message)
        if self._overlay_session_active() or self._foreground_delivery_pending:
            # A newer session owns the overlay (or is one statement away from
            # claiming it); its own transcript must stay the one that
            # Copy/Insert act on. The notification above is the report then.
            return False
        if self._stream_ending_has_only_its_offer():
            # The batch has its own queue row. Replacing Insert here would
            # remove the only way to paste the earlier stream's exact ending.
            return False
        # Nothing newer is on screen, so this transcript becomes what the
        # overlay shows — and therefore what Copy and Insert act on. The
        # Edit target moves with the text: one queued transcript brings its
        # own entry, a coalesced paste of several has no single entry and
        # Edit refuses rather than writing onto an older dictation's.
        self._paint_insert_offer(
            message,
            text.strip(),
            row=entry,
            history_entry=job.history_entry if job_count == 1 else None,
            may_have_pasted=may_have_pasted,
            takes_shown_pair=True,
        )
        return True

    def _paint_insert_offer(
        self,
        message: str,
        transcript: str,
        *,
        row: _UndeliveredInsert | None,
        history_entry: TranscriptHistoryEntry | None,
        may_have_pasted: bool,
        takes_shown_pair: bool,
    ) -> None:
        """Show a transcript whose paste failed or is doubtful, with its offer.

        Insert is offered unless the keystroke may have pasted it already;
        it pastes exactly ``transcript`` and retires ``row`` on success.
        """
        created_at = row.created_at if row is not None else None
        if takes_shown_pair:
            self._set_last_transcript(transcript, history_entry, created_at=created_at)
            if row is not None:
                if row.fallback_result is None:
                    row.fallback_result = self._shown_repaste_result
                else:
                    self._shown_repaste_result = row.fallback_result
        self._insert_offer_revision += 1
        self._insert_action_text = transcript
        self._insert_action_fallback_result = None
        self._insert_action_rows = (row,) if row is not None else ()
        self._insert_action_entry = history_entry
        self._insert_action_append = row.stream_append if row else None
        self._insert_action_created_at = created_at
        self._shown_transcript_row = row
        self._insert_offer_may_have_pasted = may_have_pasted
        detail = f"{message}\n\n{transcript}" if transcript else message
        # One value for Copy and Insert; a raw text here and the stripped
        # one there would let the two act on different strings.
        self._paint_not_inserted(
            detail,
            transcript,
            may_have_pasted=may_have_pasted,
            rows=self._insert_action_rows,
            entry=history_entry,
        )
        self._reveal_overlay_result(is_error=True)

    def _paint_not_inserted(
        self,
        detail: str,
        transcript: str,
        *,
        may_have_pasted: bool,
        rows: Sequence[_UndeliveredInsert],
        entry: TranscriptHistoryEntry | None,
        failure: bool = False,
    ) -> None:
        """The one writer of a transcript that exists but is not (surely) in
        its window: every Insert offer and every "check the window" report.

        Owner's decision 2026-10-17: nothing failed that Retry could redo and
        the text is safe in history, so this is a warning, not the red Error
        that stays for failures without a transcript. The overlay state is
        still Error (every control and check keys on it); ``warning`` makes
        the overlay paint it orange under the word that says what happened.
        ``may_have_pasted`` decides both the word and the action from the one
        fact: a keystroke that went out means the text is most likely in the
        window, so "Check window" and no Insert; otherwise "Not inserted"
        with Insert. ``rows`` and ``entry`` are what an edit of
        ``transcript`` reaches (`_edit_reaches`).

        ``failure``: a real failure arrived while the offer is pending (a
        hotkey that did not register, a model that did not load, a setting
        that was not saved). Severity wins (lead's decision 2026-10-17): it
        is painted as the red Error, but the offer -- the transcript, Copy,
        Insert (unless ``may_have_pasted``), the detail -- is kept exactly,
        so the failure never costs the transcript. ``warning`` is always
        passed, None for that red Error: the writer has decided, which is
        what `FakeOverlay` checks for an Insert offer.
        """
        if failure:
            warning = None
        elif may_have_pasted:
            warning = OVERLAY_WARNING_CHECK_WINDOW
        else:
            warning = OVERLAY_WARNING_NOT_INSERTED
        self._insert_button_detail = None if may_have_pasted else detail
        self._underlying_offer_error = None
        self._overlay.set_state(
            "Error",
            detail,
            copy_text=transcript,
            error_action=(
                OVERLAY_ERROR_ACTION_NONE
                if may_have_pasted
                else OVERLAY_ERROR_ACTION_INSERT
            ),
            editable=self._edit_reaches(transcript, rows, entry),
            warning=warning,
        )

    # -- Paste target check ---------------------------------------------------

    def _paste_check(
        self,
        text: str,
        history_entry: TranscriptHistoryEntry | None,
        *,
        created_at: datetime,
        identity: str,
        background: bool,
        owns_shown_result: bool,
        can_claim_idle: bool = False,
        parts: Sequence[tuple[TranscriptHistoryEntry | None, str]] = (),
        stream_append: _StreamAppend | None = None,
        whole_delivery: object | None = None,
        fallback_result: _RepasteResult | None = None,
        included_results: frozenset[_RepasteResult] = frozenset(),
    ) -> _PasteCheck:
        """The check of the paste that just reported success.

        The caller knows whether it owns the shown result. A background
        delivery can also take an idle overlay, where it must supply its
        own text and Edit target. Save the screen only for those two cases.
        Equal Done text can belong to another dictation, and a pending
        Insert offer keeps its screen.
        """
        shown = (self._overlay.state, self._overlay.detail)
        owns_idle = (
            can_claim_idle
            and shown[0] == "Idle"
            and not self._overlay_session_active()
            and not self._foreground_delivery_pending
        )
        own = not self._insert_action_text and (
            owns_idle or (owns_shown_result and shown[0] == "Done")
        )
        parts = tuple(parts)
        if fallback_result is not None and stream_append is None and len(parts) > 1:
            fallback_result.group_parts = parts
        return _PasteCheck(
            text=text,
            history_entry=history_entry,
            created_at=created_at,
            identity=identity,
            background=background,
            overlay_shown=shown if own else None,
            overlay_owner=self._shown_owner,
            takes_shown_pair=owns_idle,
            foreground=self._last_insert_foreground,
            paste_serial=self._paste_serial,
            capture=self._audio_capture,
            parts=parts,
            receipt_id=self._pending_receipt_id(),
            whole_delivery=whole_delivery,
            stream_append=stream_append,
            fallback_result=fallback_result,
            included_results=included_results,
        )

    def _pending_receipt_id(self) -> int | None:
        """The last paste's transaction id while its read receipt is to come."""
        pending = getattr(self._text_inserter, "pending_receipt_id", None)
        return pending() if callable(pending) else None

    def _await_receipt_without_check(self, check_id: int, pending: _PasteCheck) -> None:
        """No target check runs for this paste: its read receipt still may."""
        if pending.receipt_id is not None and not self._shutdown_started:
            self._paste_checks[check_id] = replace(
                pending, caret_verdict=VERDICT_UNKNOWN
            )

    def _check_paste_target(
        self, pending: _PasteCheck, *, tone_if_refused: bool = True
    ) -> None:
        """A paste reported success: check its target, then play the tone.

        A SendInput Ctrl+V into a focused button, list item or page body
        reports success and inserts nothing (the r27 investigation: Edge
        fires its paste event even there). `PasteTargetCheck` asks on its
        worker whether the focus shows a caret; its answer arrives through
        `paste_target_checked`. Without a check -- none configured, one
        still running, a thread that cannot start -- the tone plays at once
        and nothing else changes; a re-paste passes ``tone_if_refused``
        False, since its check is refused exactly when it repeats a paste
        whose check still runs, and the tone would confirm nothing (a check
        that raised is not a refusal and always plays it). Nothing here
        waits.

        A paste with a read receipt to come (`_PasteCheck.receipt_id`) stays
        registered after the check answered, or without any check, until
        `_on_paste_receipt` hears whether a program fetched the transcript.

        A check still waiting for a paste of the same text into the same
        window is dropped once this paste's own check has started: this
        paste repeated it, so the earlier verdict -- read before it -- would
        report as missing a text the user has just pasted again. When this
        check is refused, the earlier one stays and decides; dropping it
        then left neither paste with a verdict (the second review). Only a
        check still running is dropped this way: an entry whose check has
        answered waits for its read receipt alone, and that receipt is about
        the earlier paste's own clipboard write, which no later paste
        repeats.
        """
        self._paste_check_counter += 1
        check_id = self._paste_check_counter
        if not tone_if_refused:
            self._drop_receipts_of_repeated_text(pending)
        checker = self._paste_target_check
        if checker is None or self._shutdown_started:
            self._play_completion_beep()
            self._await_receipt_without_check(check_id, pending)
            return
        emit = self.paste_target_checked.emit
        try:
            started = checker.request(
                lambda reading: emit(check_id, reading.verdict, reading.evidence()),
                expected_foreground=pending.foreground,
            )
        except Exception:
            self._logger.exception("paste_target_check could not start")
            started = False
            # Not a refusal: no earlier check holds the worker, so there is no
            # verdict to wait for and the tone is as due as for any other paste.
            tone_if_refused = True
        if not started:
            self._log_paste_target_check(
                check_id, VERDICT_UNKNOWN, "note=not_started", pending
            )
            if tone_if_refused:
                self._play_completion_beep()
            self._await_receipt_without_check(check_id, pending)
            return
        repeated = [
            waiting_id
            for waiting_id, waiting in self._paste_checks.items()
            if waiting.caret_verdict is None
            and self._repeats_paste(waiting, pending)
            and waiting.foreground == pending.foreground
        ]
        for waiting_id in repeated:
            del self._paste_checks[waiting_id]
            self._logger.info("paste_target_check id=%d dropped=repeated", waiting_id)
        self._paste_checks[check_id] = pending
        QtCore.QTimer.singleShot(
            PASTE_TARGET_CHECK_TIMEOUT_MS,
            self,
            lambda: self._on_paste_target_checked(
                check_id, VERDICT_UNKNOWN, "note=timeout"
            ),
        )

    @staticmethod
    def _repeats_paste(waiting: _PasteCheck, pending: _PasteCheck) -> bool:
        """Whether the pending paste repeats the same result and payload."""
        previous, current = waiting.stream_append, pending.stream_append
        if (
            previous is not None
            and current is None
            and previous.delivery is pending.whole_delivery
        ):
            # Repeating this entire result also repeats its own suffix.
            return True
        if previous is not None or current is not None:
            return (
                previous is not None
                and current is not None
                and previous.delivery is current.delivery
            )
        if waiting.fallback_result is not pending.fallback_result:
            # Equal text and no History entry can still be two dictations.
            return False
        if waiting.history_entry != pending.history_entry:
            return False
        if waiting.parts and pending.parts and waiting.parts != pending.parts:
            return False
        return waiting.text.strip() == pending.text.strip()

    def _drop_receipts_of_repeated_text(self, pending: _PasteCheck) -> None:
        """A re-paste goes out: receipts for the repeated result are moot.

        The user is pasting this result again, into whichever window, so an
        "unread" receipt of its earlier paste would list as missing what they
        have just dealt with. Only pastes whose target check has answered: a
        running check keeps the rule of `_check_paste_target`.
        """
        for waiting_id, waiting in list(self._paste_checks.items()):
            if waiting.caret_verdict is not None and self._repeats_paste(
                waiting, pending
            ):
                del self._paste_checks[waiting_id]
                self._logger.info("paste_receipt id=%d dropped=repeated", waiting_id)

    def _log_paste_target_check(
        self, check_id: int, verdict: str, evidence: str, pending: _PasteCheck
    ) -> None:
        """One INFO line per check: verdict, evidence, never the text.

        `evidence` is `CaretReading.evidence()` -- class names and caret
        answers -- or the reason no reading exists, so the log of real use
        shows which applications the check misjudges.
        """
        self._logger.info(
            "paste_target_check id=%d verdict=%s %s background=%s chars=%d",
            check_id,
            verdict,
            evidence,
            pending.background,
            len(pending.text),
        )

    @QtCore.Slot(int, str, str)
    def _on_paste_target_checked(
        self, check_id: int, verdict: str, evidence: str
    ) -> None:
        """The check's answer, or its timeout -- whichever comes first.

        A paste with a read receipt to come stays registered for
        `_on_paste_receipt`, with this verdict. The receipt never overrules
        the caret the other way round: Chrome and Edge fetch the clipboard
        text on every Ctrl+V, with the focus on a text field, a button or
        the page body alike (measured 2026-11-25), so a fetched transcript
        says nothing about the element.
        """
        self._apply_history_trims()
        pending = self._paste_checks.get(check_id)
        if pending is None or pending.caret_verdict is not None:
            return
        del self._paste_checks[check_id]
        self._log_paste_target_check(check_id, verdict, evidence, pending)
        if self._shutdown_started:
            return
        doubtful_row = None
        if verdict == VERDICT_NOT_TEXT_FIELD:
            doubtful_row = self._report_paste_outside_text_field(pending)
        elif self._recording_started_since(pending):
            self._logger.info(
                "completion_tone_skipped id=%d reason=recording", check_id
            )
        else:
            self._play_completion_beep()
        if pending.receipt_id is not None:
            self._paste_checks[check_id] = replace(
                pending, caret_verdict=verdict, doubtful_row=doubtful_row
            )

    @QtCore.Slot(int, str, str)
    def _on_paste_receipt(
        self, transaction_id: int, verdict: str, evidence: str
    ) -> None:
        """A paste's final read receipt (`clipboard_owner`).

        "unread": the transcript left the clipboard without any program
        having fetched it, so it is in no window -- reported as a failed
        paste. Anything else changes nothing: the paste stands as reported.
        Receipts of pastes nobody registered -- streaming inserts, a paste
        the user repeated -- end here.
        """
        self._apply_history_trims()
        found = next(
            (
                (check_id, check)
                for check_id, check in self._paste_checks.items()
                if check.receipt_id == transaction_id
            ),
            None,
        )
        if found is None or self._shutdown_started:
            return
        check_id, pending = found
        self._logger.info(
            "paste_receipt_applied id=%d check=%d verdict=%s caret=%s chars=%d",
            transaction_id,
            check_id,
            verdict,
            pending.caret_verdict,
            len(pending.text),
        )
        if verdict != RECEIPT_UNREAD and pending.caret_verdict is None:
            # The target check still runs and decides alone from here.
            self._paste_checks[check_id] = replace(pending, receipt_id=None)
            return
        del self._paste_checks[check_id]
        if verdict == RECEIPT_UNREAD:
            self._report_paste_never_fetched(pending)

    def _recording_started_since(self, pending: _PasteCheck) -> bool:
        """Whether a recording other than the paste's own began meanwhile.

        Before the check the tone played right after the paste; waiting up
        to `PASTE_TARGET_CHECK_TIMEOUT_MS` for the verdict, it could play
        into the microphone of a recording the user started in between.
        """
        capture = self._audio_capture
        return self._recording_start_in_progress or (
            capture is not None and capture is not pending.capture
        )

    def _report_paste_never_fetched(self, pending: _PasteCheck) -> None:
        """Report a paste whose transcript no program took from the clipboard.

        Evidence, where the caret is a guess: the text is in no window. So
        this is a failed paste -- its row stays listed whatever is pasted
        after it and the re-paste joins it -- and it is reported even when a
        later paste has gone out since. That is the case the owner lost
        transcripts to with several results queued (2026-11-24): the
        doubtful row of the one that missed was dropped by the next paste.
        A row the target check already listed for this paste becomes that
        failed row; the user has its report.
        """
        row = pending.doubtful_row
        if row is not None and any(row is entry for entry in self._undelivered_inserts):
            row.outside_text_field = False
            self._logger.info("undelivered_insert_confirmed row=%d", row.row_id)
            self._update_queue_overlay()
            return
        transcript = pending.text if pending.stream_append else pending.text.strip()
        entry = self._record_undelivered_insert(
            transcript,
            may_have_pasted=False,
            created_at=pending.created_at,
            history_entry=pending.history_entry,
            parts=pending.parts,
            stream_append=pending.stream_append,
            fallback_result=pending.fallback_result,
            included_results=pending.included_results,
        )
        message = (
            f"{pending.identity} pasted, but no window took the text from the "
            "clipboard, so nothing was inserted."
        )
        overlay_free = (
            not self._overlay_session_active()
            and not self._foreground_delivery_pending
            # A None snapshot (not this paste's screen) never matches.
            and self._shown_owner is pending.overlay_owner
            and (self._overlay.state, self._overlay.detail) == pending.overlay_shown
        )
        if pending.background or not overlay_free:
            tray = message
            if entry is not None and entry.saved_in_history:
                tray += " The text is saved in history."
            hint = self._undelivered_hint()
            if hint:
                tray = f"{tray} {hint}"
            self.background_insertion_failed.emit(tray)
        if not overlay_free:
            return
        self._paint_insert_offer(
            f"{message} Click into the field and press Insert.",
            transcript,
            row=entry,
            history_entry=pending.history_entry,
            may_have_pasted=False,
            takes_shown_pair=pending.takes_shown_pair,
        )

    def _report_paste_outside_text_field(
        self, pending: _PasteCheck
    ) -> _UndeliveredInsert | None:
        """Report a paste whose focus did not look like a text field.

        No completion tone. Listed like a failed paste and insertable: the
        check can be wrong (an editor drawing its own caret), so the user
        decides after looking at the window, and a re-paste that inserts
        the text retires the row. The overlay shows it, with Insert, while
        it still shows what it showed right after the paste; otherwise --
        and for every queued paste -- the tray carries it. A verdict that
        arrives after a later dictation was pasted leaves its screen alone.
        Keep the row if History has no complete copy. A queued result pasted
        in between does not supersede this paste.
        """
        transcript = pending.text if pending.stream_append else pending.text.strip()
        superseded = self._newest_pasted_dictation >= pending.paste_serial
        entry = (
            None
            if superseded and pending.saved_in_history
            else self._record_undelivered_insert(
                transcript,
                may_have_pasted=False,
                created_at=pending.created_at,
                history_entry=pending.history_entry,
                outside_text_field=True,
                doubt_serial=pending.paste_serial,
                parts=pending.parts,
                stream_append=pending.stream_append,
                fallback_result=pending.fallback_result,
                included_results=pending.included_results,
            )
        )
        message = (
            f"{pending.identity} pasted, but the focused element does not "
            "look like a text field."
        )
        overlay_free = (
            not superseded
            and not self._overlay_session_active()
            and not self._foreground_delivery_pending
            # A None snapshot (not this paste's screen) never matches.
            and self._shown_owner is pending.overlay_owner
            and (self._overlay.state, self._overlay.detail) == pending.overlay_shown
        )
        if pending.background or not overlay_free:
            if pending.saved_in_history:
                tray = (
                    f"{message} It may not have been inserted; the text is saved "
                    "in history."
                )
            else:
                tray = (
                    f"{message} The complete text could not be saved in history. "
                    "Check the target window before inserting it again."
                )
            hint = self._undelivered_hint()
            if hint:
                tray = f"{tray} {hint}"
            self.background_insertion_failed.emit(tray)
        if not overlay_free:
            return entry
        self._paint_insert_offer(
            f"{message} If nothing appeared, click into the field and press Insert.",
            transcript,
            row=entry,
            history_entry=pending.history_entry,
            may_have_pasted=False,
            takes_shown_pair=pending.takes_shown_pair,
        )
        return entry

    def _flush_deferred_background_results(
        self,
        *,
        ignore_active_transcription: bool = False,
        hold_key: tuple[object, object] | None = None,
    ) -> bool:
        """Deliver the completed results nothing is blocking any more.

        Returns True when a failed insert claimed the overlay's Error state.
        A caller that writes its own state afterwards has to know: an Error
        painted here carries the transcript and the Insert action that is the
        only way to recover it, and overwriting that one statement later left
        the transcript in history alone.

        The paste pace: a group that would paste while the previous paste's
        clipboard-restore window is still open (`_paste_pace_wait_s`) stays
        queued, marked `paste_paced`, and `_paste_pace_timer` flushes again
        when the window ends, so everything that arrived meanwhile for the
        same window goes out as one paste. A second paste inside the window
        overwrote the clipboard while the first target -- a renderer that
        reads it late -- had not read it yet. The window is global, because
        the clipboard is: a late reader of one window's paste reads whatever
        the clipboard holds then. Streaming live inserts never come through
        here; they pace themselves through the locked prefix. ``hold_key``
        holds that one group back unpasted for a foreground result that is
        about to join it.
        """
        self._apply_history_trims()
        if not self._deferred_background_results:
            return False
        single_group = self._insert_target_is_current_window()
        # Deferral is per job: with an active capture, only results targeting
        # the current foreground window may insert (immediate mode); the rest
        # stay queued for the next flush. A paced result waits for nothing but
        # the restore window -- it may be the foreground result itself, and a
        # transcription started since must not hold it back.
        pending = []
        still_deferred = []
        relisted = False
        for job, text in sorted(
            self._deferred_background_results, key=lambda item: item[0].token
        ):
            if self._should_defer_background_insertion(
                ignore_active_transcription=(
                    ignore_active_transcription or job.paste_paced
                ),
                job=job,
            ):
                # Deferred by a recording or a window again: listed as before.
                relisted = relisted or job.pace_held
                job.pace_held = False
                still_deferred.append((job, text))
            else:
                pending.append((job, text))
        self._deferred_background_results = still_deferred
        if not pending:
            if relisted:
                self._update_queue_overlay()
            return False
        # Coalesce results that target the same window into one paste: each
        # separate paste is its own clipboard set/paste/restore cycle and thus
        # its own race window against the target app, so six queued results
        # used to mean six chances to lose one.
        claimed_overlay = False
        paced_wait_s = 0.0
        for pairs, text, key in self._coalesced_deferred_inserts(
            pending,
            single_group=single_group,
        ):
            jobs = [job for job, _text in pairs]
            held = key == hold_key
            wait_s = 0.0 if held else self._paste_pace_wait_s()
            if held or wait_s > 0.0:
                for job in jobs:
                    job.insertion_deferred = True
                    job.paste_paced = job.paste_paced or not held
                    job.pace_held = job.pace_held or not held
                self._deferred_background_results.extend(pairs)
                if not held:
                    paced_wait_s = max(paced_wait_s, wait_s)
                    self._logger.info(
                        "paste_paced wait_ms=%d joined=%d tokens=%s",
                        _pace_ms(wait_s),
                        len(jobs),
                        [job.token for job in jobs],
                    )
                continue
            for job in jobs:
                job.insertion_deferred = False
            if jobs[0].stream_tail_for:
                try:
                    claimed_overlay = (
                        self._insert_paced_stream_tail(jobs[0], text) or claimed_overlay
                    )
                except Exception:
                    self._logger.exception("Failed to append the end of a stream")
                    self.background_insertion_failed.emit(
                        "Check the target window for the end of the streaming transcript."
                    )
                finally:
                    self._finish_transcription_job(jobs[0].token)
                continue
            # Each result with its own entry, so an edit of one of them
            # reaches a row the joined paste leaves behind.
            parts = (
                tuple((job.history_entry, part.strip()) for job, part in pairs)
                if len(jobs) > 1
                else ()
            )
            if len(jobs) > 1:
                self._logger.info(
                    "Coalescing %d deferred transcription inserts into one "
                    "paste. tokens=%s",
                    len(jobs),
                    [job.token for job in jobs],
                )
            try:
                _inserted, claimed = self._insert_background_transcription(
                    jobs[0],
                    text,
                    job_count=len(jobs),
                    parts=parts,
                    recorded_after_paste=max(job.recorded_after_paste for job in jobs),
                )
                claimed_overlay = claimed or claimed_overlay
            except Exception:
                self._logger.exception(
                    "Failed to insert deferred background transcription; "
                    "saved to history only. tokens=%s",
                    [job.token for job in jobs],
                )
                claimed_overlay = (
                    self._report_background_insertion_failure(
                        jobs[0],
                        text,
                        job_count=len(jobs),
                        parts=parts,
                    )
                    or claimed_overlay
                )
            for job in jobs:
                self._finish_transcription_job(job.token)
        if paced_wait_s > 0.0:
            # Restarted, never left running from an earlier hold: every flush
            # reads the window afresh, and the last read is the one to keep.
            self._paste_pace_timer.start(_pace_ms(paced_wait_s))
        # The held rows now read "Pending insert".
        self._update_queue_overlay()
        return claimed_overlay

    def _coalesced_deferred_inserts(
        self,
        pending: list[tuple[_TranscriptionJob, str]],
        *,
        single_group: bool = False,
    ) -> list[tuple[list[tuple[_TranscriptionJob, str]], str, tuple[object, object]]]:
        """Group token-ordered deferred results by their insertion target.

        Each group is ``(its results, their joined text, its target key)``.
        """
        groups: list[tuple[list[tuple[_TranscriptionJob, str]], tuple]] = []
        index_by_target: dict[tuple, int] = {}
        for job, text in pending:
            key = self._paste_group_key(job, single_group=single_group)
            if job.stream_tail_for:
                # A tail must preserve its leading space and its own identity.
                # Do not let a later whole result join one before this tail.
                index_by_target.pop(key, None)
                groups.append(([(job, text)], key))
                continue
            index = index_by_target.get(key)
            if index is None:
                index_by_target[key] = len(groups)
                groups.append(([(job, text)], key))
            else:
                groups[index][0].append((job, text))
        return [
            (pairs, _join_transcripts([text for _job, text in pairs]), key)
            for pairs, key in groups
        ]

    @QtCore.Slot(int)
    def _on_transcription_canceled_result(self, request_token: int) -> None:
        """A worker confirmed it stopped before producing a transcript."""
        if self._shutdown_started:
            return
        if self._active_request_token == request_token:
            self._active_request_token = None
            self._last_transcribe_settings = None
        self._finish_canceled_transcription(request_token)
        self._flush_deferred_background_results()

    def _finish_canceled_transcription(self, request_token: int) -> None:
        job = self._jobs.get(request_token)
        if job is not None and job.mode == "streaming":
            job.seal_stream_partial()
        # Link the stashed text's recording before releasing its request WAV.
        self._finish_transcription_job(request_token)
        self._drop_request_audio(request_token)
        if job is not None and not job.stashed_partial.strip():
            # Cancel without a transcript discards the audio unless a failure
            # of the same recording still waits for Retry (a canceled retry).
            self._release_secured_recording(
                job.source_recording_id,
                still_needed_for_retry=self._recording_still_pending(
                    job.source_recording_id, excluding=request_token
                ),
            )

    @QtCore.Slot(int, str)
    def _on_transcription_failed_result(
        self,
        request_token: int,
        error_text: str,
    ) -> None:
        if self._shutdown_started:
            return
        with self._overlay_batch():
            self._on_transcription_failed(error_text, request_token=request_token)

    def _job_identity(self, job: _TranscriptionJob | None) -> str:
        """Short, user-facing identity of a queued transcription."""
        if job is None:
            return "A queued transcription"
        engine = (job.engine or "").strip() or "transcriber"
        model = (job.model or "").strip()
        provider = f"{engine} · {model}" if model else engine
        return f"Recording {job.created_at.strftime('%H:%M:%S')} ({provider})"

    def _report_background_failure(
        self,
        job: _TranscriptionJob | None,
        error_text: str,
        retry_available: bool,
    ) -> None:
        failure = f"{self._job_identity(job)} failed: {error_text}"
        message = failure
        if retry_available:
            message = f"{failure} The audio was kept — use Retry to try again."
        self._logger.warning("background_transcription_failed %s", message)
        # Always notify (the tray notification survives an active session);
        # additionally show it on the overlay when no live session owns it.
        self.background_transcription_failed.emit(message)
        if not self._overlay_session_active():
            if self._insert_action_text:
                # Another job's insert is still offered. A plain Error here
                # took the transcript, Copy and Insert off the screen while
                # the text stayed pending. The offer is kept under the red
                # failure like any other failure over it; its Insert takes
                # the overlay's one action slot from Retry, so the text
                # names the tray's Retry transcription instead.
                shown = failure
                if retry_available:
                    shown = (
                        f"{failure} The audio was kept — use Retry transcription "
                        "in the tray menu to try again."
                    )
                self._paint_status_keeping_offer("Error", shown)
            else:
                # Retry is right only for the failure's own promoted audio.
                self._overlay.set_state(
                    "Error",
                    message,
                    error_action=(
                        None if retry_available else OVERLAY_ERROR_ACTION_NONE
                    ),
                )
            self._reveal_overlay_result(is_error=True)

    def _on_transcription_failed(
        self,
        error_text: str,
        *,
        request_token: int | None = None,
        stopped_audio: tuple[AudioCapture, bytes] | None = None,
        flush_deferred: bool = True,
    ) -> None:
        # Whether this failure's own audio is in the retry slot, which is
        # what the Error's Retry button and its guidance are about. It
        # started as "the slot holds something", which for a failure with
        # no audio of its own described, and offered a Retry of, an older
        # failure (the wave-16 reach lens).
        preserved_audio = False
        job: _TranscriptionJob | None = None
        job_partial = ""
        if request_token is not None:
            job = self._jobs.get(request_token)
            if job is not None and job.mode == "streaming":
                job.seal_stream_partial()
                job_partial = job.stashed_partial
                if job_partial:
                    # Keep the full recording before the failure moves it to Retry.
                    self._keep_audio_of_a_delivery(job)
            if not self._is_foreground_transcription(request_token, job):
                # A queued transcription failed while a newer session is
                # active. Keep the live session's overlay state untouched and
                # keep the audio for a manual retry, but never let the failure
                # pass silently: an unreported failure looks exactly like a
                # recording that was simply never transcribed.
                retry_available = self._promote_request_audio_for_retry(
                    request_token, job
                )
                # Keyed like the foreground's mark. The recovery prompt at
                # the next start reads "failed", and an unmarked queued
                # failure left "transcribing" behind and was never offered.
                # A canceled job's failure keeps the cancel's mark: the user
                # ended it, and the prompt must not offer it back.
                if job is not None and not job.aborting:
                    self._mark_last_recording_failed(job, error_text)
                self._report_background_failure(job, error_text, retry_available)
                # The same guarded clear both sibling terminal handlers do.
                # This one did not, and a job is non-foreground while it is
                # still the active token whenever a new recording is starting
                # -- so a failure delivered in that window left the token set
                # to a job that no longer exists. If the new recording then
                # submits nothing (silence-gated, no audio captured, cancelled,
                # a watchdog abort), it stays set for the rest of the session:
                # `_should_defer_background_insertion` defers whenever the
                # token is set unless it names a registered retry, so every
                # later queued transcript is deferred and never pasted, and
                # `_overlay_session_active()` answers True forever,
                # which is what makes `show_idle_status` swallow a failed
                # hotkey registration.
                if self._active_request_token == request_token:
                    self._active_request_token = None
                self._finish_transcription_job(request_token)
                if flush_deferred:
                    self._flush_deferred_background_results()
                return
            self._active_request_token = None
            # A failure whose audio was retained replaces the slot; one with
            # no bytes of its own leaves the previous failure retryable.
            # Clearing it here discarded a queued dictation's only copy
            # (wave 15; `_retire_retry_audio_delivered_by`).
            preserved_audio = self._promote_request_audio_for_retry(request_token, job)

        # The recording this session owns in the store: the job's own, and
        # for the live stream's death the id its teardown's persist hands
        # back below -- "" when nothing was persisted or the write failed,
        # where the store's slot is the previous recording's, which the
        # history entry below then named as its audio.
        session_recording_id = job.source_recording_id if job is not None else ""
        # Whether the store's last recording is this session's: the job's
        # own answer, and for the live stream's death the persist below.
        owns_last_recording = job is not None and job.marks_last_recording
        if job is not None:
            # The foreground error saves and shows any partial below.
            job.stashed_partial = ""
        self._finish_transcription_job(request_token)
        self._focus_poll_timer.stop()
        runtime_stream_failed = (
            self._audio_capture is not None
            or self._active_stream_transcriber is not None
            or self._streaming_recording
        )
        # A dying stream runtime must keep what was already transcribed, exactly
        # like an explicit abort does: without this the text existed only as the
        # part already pasted into the target window, with nothing in history and
        # nothing for the overlay Copy action. Read before the reset below wipes
        # the streaming text state.
        partial_transcript = job_partial
        partial_source_audio_path = ""
        partial_settings = self._active_stream_settings or replace(self._settings)
        if job is not None and job_partial:
            partial_source_audio_path = job.source_audio_path
            partial_settings = job.settings
        pending_finalize = None
        kept_live_audio = ""
        if runtime_stream_failed:
            # Only the *history write* is conditional. The teardown must always
            # run: gating it too abandoned a live capture, its transcriber and
            # its runtime lease, so the microphone kept recording after the
            # overlay already said Error.
            pending_finalize = self._pending_streaming_job()
            capture, wav_bytes, queued_partial = self._teardown_active_stream_runtime()
            if stopped_audio is not None:
                # The user's Stop already collected the capture.
                capture, wav_bytes = stopped_audio
            if pending_finalize is None:
                partial_transcript = (
                    queued_partial
                    or partial_transcript
                    or self._current_streaming_partial_text()
                )
            else:
                # A finalize already in flight will deliver this session's text
                # itself; saving the partial too would write two history
                # entries for one dictation. Providers do reach that state:
                # AssemblyAI and Deepgram both record a socket error and still
                # return the accumulated text from stop_stream().
                #
                # But "it will deliver" is not "it did": a finalize that then
                # returns nothing left the whole dictation nowhere, because the
                # reset below had already wiped the live text and the rescue in
                # `_on_transcription_ready` reads the same emptied state. Stash
                # it on the job instead -- `_finish_transcription_job` writes a
                # stash that nothing cleared, and every path that delivers real
                # text clears it first. Exactly what `_request_job_stop` does
                # in the same situation.
                pending_finalize.seal_stream_partial(
                    queued_partial, self._current_streaming_partial_text()
                )
            if wav_bytes:
                # "" when this write failed, and a retry of these bytes then
                # marks nothing; the store then holds the previous recording,
                # which this session does not own.
                owns_last_recording, live_source_audio_path = (
                    self._persist_and_archive_recording(
                        capture, wav_bytes, partial_settings.language_mode
                    )
                )
                if partial_transcript.strip():
                    # Neither the rotating archive nor the last-recording slot
                    # can keep the only audio link for an incomplete result.
                    kept_live_audio = self._keep_audio_with_transcript(
                        wav_bytes,
                        # Keep a partial's link independent from the failed
                        # recording offered on restart. Discard must never
                        # delete a WAV that a History entry still owns.
                        recording_id=uuid4().hex,
                        recorded_at=datetime.now().astimezone(),
                        language_mode=partial_settings.language_mode,
                        archive=bool(live_source_audio_path),
                    )
                partial_source_audio_path = kept_live_audio or live_source_audio_path
                self._hold_failed_audio_for_retry(
                    wav_bytes, self._last_persisted_recording_id
                )
                session_recording_id = self._last_persisted_recording_id
                preserved_audio = True
        self._streaming_recording = False
        self._active_stream_transcriber = None
        self._active_stream_settings = None
        self._last_transcribe_settings = None
        # Spare the two fields the pending finalize is measured against. With
        # them cleared it took the *batch* branch of `_on_transcription_ready`
        # and pasted the whole dictation on top of the text already inserted
        # live -- and the streaming branch would have done the same, because
        # `finalize_append_only` computes its insertion against a
        # `committed_text` the reset had emptied.
        self._reset_streaming_state(
            keep_finalize_token=pending_finalize.token if pending_finalize else None
        )
        kept_detail = ""
        if partial_transcript.strip():
            entry = self._append_transcript_history(
                partial_transcript,
                partial_settings,
                "streaming",
                source_recording_id=session_recording_id,
                source_audio_path=partial_source_audio_path,
            )
            if entry is None and kept_live_audio:
                self._drop_unlinked_audio_copy(
                    kept_live_audio, slot_keeps_audio=owns_last_recording
                )
            self._set_last_transcript(
                partial_transcript,
                entry,
                created_at=(
                    job.created_at
                    if job is not None
                    else self._recorded_at_by_recording_id.get(session_recording_id)
                ),
                is_rescued_stream_partial=True,
            )
            kept_detail = (
                " The text transcribed so far was saved to history."
                if entry is not None
                else " The text transcribed so far could not be saved. Use Copy to keep it."
            )
        # The failed session no longer blocks queued inserts; flush after the
        # stream/capture teardown above so a deferred result is not left
        # pending behind a capture that was just removed.
        self._flush_deferred_background_results()
        if job is not None:
            self._mark_last_recording_failed(job, error_text)
        elif owns_last_recording:
            # The live session's own recording, written by the persist above
            # and keyed by the id it handed back. A session that persisted
            # nothing -- no audio, a refused write -- owns no recording in
            # the store, and the unconditional mark relabelled the previous
            # one.
            self._mark_last_recording_failed(
                None,
                error_text,
                session_recording_id=self._last_persisted_recording_id,
            )
        guidance = self._retry_guidance(
            has_retry_audio=preserved_audio,
            owns_last_recording=owns_last_recording,
        )
        self._overlay.set_state(
            "Error",
            f"{error_text} {guidance}{kept_detail}",
            copy_text=partial_transcript or None,
            # `None` is the Retry button, which transcribes the slot: with no
            # audio of its own this failure leaves the slot to an older
            # failure, and the button transcribed that recording under an
            # Error about this one (the wave-16 reach lens). The tray's
            # "Retry transcription" keeps reaching the slot.
            error_action=None if preserved_audio else OVERLAY_ERROR_ACTION_NONE,
        )
        self._reveal_overlay_result(is_error=True)

    @QtCore.Slot(object, str)
    def _on_stream_partial_result(self, token: object, text: str) -> None:
        if self._shutdown_started or token is not self._stream_session_token:
            return
        if self._audio_capture is None and self._stream_finalize_pending:
            job = self._pending_streaming_job()
            if job is not None:
                partial = normalize_stream_text(text)
                if partial:
                    job.post_stop_partial = partial
            return
        self._on_transcription_partial(text)

    def _on_transcription_partial(self, partial_text: str) -> None:
        if self._shutdown_started:
            return
        if not self._streaming_recording or self._audio_capture is None:
            return
        if self._stream_abort_requested:
            return
        text = normalize_stream_text(partial_text)
        if not text:
            return
        display_text = text
        if STREAMING_ABORT_ON_FOCUS_CHANGE and not self._is_stream_target_active():
            self._request_stream_abort(
                "Streaming aborted: target window focus changed.",
                beep=STREAMING_BEEP_ON_ABORT,
            )
            return
        if STREAMING_LIVE_INSERT_ENABLED:
            # The timer ticks every STREAMING_FOCUS_POLL_MS; a partial that
            # arrives between a window switch and the next tick must not
            # paste into the new window, so the same check runs here first.
            self._on_stream_focus_poll()
        if (
            STREAMING_LIVE_INSERT_ENABLED
            and not self._stream_insertion_suspended
            and not self._stream_live_insert_held()
        ):
            previous_committed = self._stream_text_state.committed_text
            append = self._stream_text_state.apply_partial_append_only(text)
            display_text = append.display_text
            if append.insertion:
                inserted = self._insert_text_at_target(
                    append.insertion,
                    restore_focus=False,
                    copy_on_error=False,
                    show_overlay_error=False,
                )
                if inserted or self._last_insert_may_have_pasted:
                    self._stream_kept_paste = getattr(
                        self._text_inserter, "last_kept_paste", None
                    )
                if inserted:
                    self._stream_insert_failures = 0
                elif self._last_insert_may_have_pasted:
                    # The send or its cleanup failed after the target may
                    # have received the paste. Keep the commit and give that
                    # target time to read before a later append replaces it.
                    self._stream_insert_failures = 0
                    self._stream_insert_ambiguous = True
                    self._logger.warning(
                        "Live insert reported a post-paste failure; keeping the "
                        "commit so the text is not inserted twice."
                    )
                else:
                    # Do not end the dictation over one failed paste. The usual
                    # cause is a modifier key still held down, which turns the
                    # injected Ctrl+V into Ctrl+Alt+V — transient, and fatal
                    # only because this used to abort. Take the commit back so
                    # the same words are offered again on the next partial.
                    self._stream_text_state.rollback_commit(previous_committed)
                    self._stream_insert_failures += 1
                    if (
                        self._stream_insert_failures
                        >= STREAMING_LIVE_INSERT_RETRY_LIMIT
                    ):
                        # With the last failure's reason: when it is the
                        # same every time (WM_PASTE refused for a Chromium
                        # window), it names the fix.
                        message = (
                            "Streaming aborted: the target window kept "
                            "rejecting inserted text."
                        )
                        self._request_stream_abort(
                            f"{message} {self._last_insert_error_text}".strip(),
                            beep=STREAMING_BEEP_ON_ABORT,
                        )
                        return
                    self._logger.debug(
                        "Live insert failed (%d/%d); retrying on the next partial.",
                        self._stream_insert_failures,
                        STREAMING_LIVE_INSERT_RETRY_LIMIT,
                    )
                    return
        else:
            # Suspended for another window, or held for an earlier result.
            # Keep the live text current even though nothing is pasted.
            # `_current_streaming_partial_text` prefers `live_text`, so
            # leaving it stale made an abort or a dropped socket save the
            # text from before the window switch and silently drop
            # everything dictated after it. Only `committed_text` stays
            # where it is -- that tracks what actually reached a document,
            # and the finalize inserts the whole tail past it at stop.
            self._stream_text_state.live_text = display_text
            self._stream_text_state.last_partial_text = display_text
            self._stream_last_partial_text = text
        if len(display_text) > STREAMING_OVERLAY_MAX_CHARS:
            display_text = display_text[-STREAMING_OVERLAY_MAX_CHARS:]
            display_text = f"...{display_text}".strip()
        self._overlay.set_state("Listening", f"Live: {display_text}")

    @QtCore.Slot(object, str)
    def _on_stream_runtime_failed(self, token: object, error_text: str) -> None:
        """Handle a streaming runtime failure of the session `token` names.

        The token is checked before anything else, because the activity test
        below cannot tell whose failure this is: it is satisfied by *any* live
        capture, so a provider that fired `on_error` after its session was
        cancelled tore down the ordinary batch recording the user had started
        since -- the microphone stopped and the overlay went from Listening to
        Error. The real Nemotron worker produced exactly that callback for an
        aborted run.

        The activity test is kept behind the identity test rather than
        replaced by it. `_stream_session_token` is set by
        `_begin_stream_connect`, i.e. before the capture exists, and the arm
        that handles a failing `_build_audio_capture` returns without
        `_reset_streaming_state` -- so a token can be current while no session
        is running, and that is the case the activity test still answers.

        A failure of the live session that arrives after the stop is the
        finalize worker's to report. The stop does not retire the session's
        callback -- the provider keeps it wired until its own `stop_stream()`
        takes the lock, and before that the worker is still queued or still
        joining the flush -- so a socket that died in that window passed both
        gates here, and `_on_transcription_failed` painted Error, marked the
        recording failed and reset the session under the worker. The worker's
        `stop_stream()` then delivered its transcript as a second, competing
        success (Done painted over Error, both marks on one recording), or its
        own failure as a second Error. Every provider's `stop_stream()`
        answers a dead socket with the text it has or, having none, with the
        failure it recorded, so the worker's terminal signal already carries
        this failure exactly once.
        """
        if self._shutdown_started:
            return
        if token is not self._stream_session_token:
            self._logger.info(
                "Ignoring a streaming runtime failure from a retired session: %s",
                error_text,
            )
            return
        if self._stream_finalize_pending:
            self._logger.info(
                "stream_runtime_failed_after_stop: the finalize reports it: %s",
                error_text,
            )
            return
        if not (
            self._audio_capture is not None
            or self._active_stream_transcriber is not None
            or self._streaming_recording
        ):
            return
        self._on_transcription_failed(error_text)

    @QtCore.Slot()
    def _on_stream_focus_poll(self) -> None:
        """React to the target window losing focus during a live stream.

        Live insertion writes at the caret, so once another window is in
        front the words would land in the wrong document. Ending the whole
        session for that was too blunt: users switch windows mid-thought,
        and a dictation that was still going lost its remaining flow. The
        session now keeps running with insertion suspended, and everything
        recorded meanwhile is delivered at stop into the window the
        recording started in.

        `STREAMING_ABORT_ON_FOCUS_CHANGE` restores the old hard abort.
        """
        if not self._streaming_recording or self._stream_abort_requested:
            return
        if self._is_stream_target_active():
            if self._stream_insertion_suspended:
                self._stream_insertion_suspended = False
                self._logger.info(
                    "streaming_insertion_resumed: the recording target is in "
                    "front again."
                )
            return
        if STREAMING_ABORT_ON_FOCUS_CHANGE:
            self._request_stream_abort(
                "Streaming aborted: target window focus changed.",
                beep=STREAMING_BEEP_ON_ABORT,
            )
            return
        if self._stream_insertion_suspended:
            return
        self._stream_insertion_suspended = True
        self._logger.info(
            "streaming_insertion_suspended: the recording target is not in "
            "focus; the dictation continues."
        )

    @QtCore.Slot(str, bool)
    def _on_stream_abort_requested(self, reason: str, beep: bool) -> None:
        if self._shutdown_started:
            return
        self._abort_streaming_session(
            reason,
            beep=beep,
            finalize_stream=False,
            preserve_audio=True,
        )

    def _request_stream_abort(self, reason: str, beep: bool) -> None:
        if self._stream_abort_requested:
            return
        self._stream_abort_requested = True
        self._cancel_active_stream_audio()
        emit_beep = beep
        if beep:
            try:
                threading.Thread(
                    target=self._play_abort_beep,
                    name="stt_app_abort_beep",
                    daemon=True,
                ).start()
                emit_beep = False
            except Exception:
                emit_beep = beep
        self.stream_abort_requested.emit(reason, emit_beep)

    def _abort_streaming_session(
        self,
        reason: str,
        *,
        beep: bool,
        finalize_stream: bool,
        preserve_audio: bool = False,
    ) -> None:
        self._stream_abort_requested = True
        self._cancel_active_stream_audio()
        if beep:
            self._play_abort_beep()

        partial_settings = self._active_stream_settings or replace(self._settings)

        self._focus_poll_timer.stop()
        capture = self._audio_capture
        self._audio_capture = None
        self._cancel_audio_callback_watchdog(capture)
        wav_bytes = b""
        if capture is not None:
            try:
                # Not the user's stop: no backlog wait (`AudioCapture.stop`).
                wav_bytes = capture.stop(drain=False)
            except Exception:
                self._logger.exception("Failed to stop audio capture during abort")
        # The recording this session owns in the store: the one this persist
        # writes, keyed by the id it hands back; "" when nothing is persisted
        # or the write failed, where the slot is the previous recording's --
        # which the unkeyed mark relabelled canceled and the history entry
        # below named as its audio.
        session_recording_id = ""
        persisted, source_audio_path = self._persist_and_archive_recording(
            capture,
            wav_bytes,
            partial_settings.language_mode,
            persist_audio=preserve_audio and bool(wav_bytes),
        )
        if persisted:
            session_recording_id = self._last_persisted_recording_id
            try:
                self._last_recording_store.mark_canceled(
                    reason, expected_recording_id=session_recording_id or None
                )
            except Exception:
                self._logger.exception("Failed to persist aborted streaming recording")

        # Seal the partial handoff before resetting the displayed text. Its
        # last provider update can still be waiting in the Qt queue.
        partial_transcript = (
            self._retire_active_stream_runtime(finalize=finalize_stream)
            or self._current_streaming_partial_text()
        )

        self._streaming_recording = False
        self._active_stream_settings = None
        self._reset_streaming_state()
        if partial_transcript.strip():
            entry = self._append_transcript_history(
                partial_transcript,
                partial_settings,
                "streaming",
                source_recording_id=session_recording_id,
                source_audio_path=source_audio_path,
            )
            self._set_last_transcript(
                partial_transcript,
                entry,
                created_at=self._recorded_at_by_recording_id.get(session_recording_id),
                is_rescued_stream_partial=True,
            )
            history_note = (
                "saved to history" if entry is not None else "use Copy to keep it"
            )
            # Both paints: the abort never writes the retry slot, so the Retry
            # button (`error_action` None) transcribed whatever older failure
            # the slot held, or answered "No failed transcription to retry";
            # the aborted session's own audio is the last recording file.
            self._overlay.set_state(
                "Error",
                f"{reason} Partial transcript ({history_note}): {partial_transcript}",
                copy_text=partial_transcript,
                error_action=OVERLAY_ERROR_ACTION_NONE,
            )
        else:
            self._overlay.set_state(
                "Error", reason, error_action=OVERLAY_ERROR_ACTION_NONE
            )
        self._reveal_overlay_result(is_error=True)
        # Aborting this session removed the capture that was blocking any
        # deferred background inserts; deliver every completed one now — even if
        # another transcription is still running — instead of leaving them stuck.
        self._flush_deferred_background_results(ignore_active_transcription=True)
        self._recording_released_microphone()

    def _play_abort_beep(self) -> None:
        try:
            import winsound  # type: ignore
        except ImportError:
            winsound = None

        if winsound is not None:
            try:
                winsound.Beep(STREAMING_ABORT_BEEP_HZ, STREAMING_ABORT_BEEP_DURATION_MS)
                return
            except Exception:
                pass
            try:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                return
            except Exception:
                pass

        try:
            QtGui.QGuiApplication.beep()
        except Exception:
            pass

    def _is_stream_target_active(self) -> bool:
        target_window = self._target_window_handle
        target_signature = self._target_focus_signature
        if not (target_window or (target_signature and target_signature[0])):
            # Keep the live transcript without sending keystrokes to a window
            # that came into focus after the recording began.
            return False
        current_signature = self._current_focus_signature()
        if current_signature is None:
            return False

        current_foreground, current_focus, current_caret = current_signature
        if target_window and current_foreground not in {None, target_window}:
            return False
        if target_signature is not None:
            target_foreground, target_focus, target_caret = target_signature
            if (
                target_focus is not None
                and current_focus is not None
                and current_focus != target_focus
            ):
                return False
            if (
                target_caret is not None
                and current_caret is not None
                and current_caret != target_caret
            ):
                return False
            return target_foreground in {None, current_foreground}

        return current_foreground in {None, target_window}

    def _current_foreground_window(self) -> int | None:
        getter = getattr(self._window_focus_helper, "get_foreground_window", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                self._logger.exception("Failed to read foreground window")
                return None
        return self._window_focus_helper.capture_target_window()

    def _refuse_recording_start(self, detail: str) -> None:
        """Paint a refusal without discarding a pending Insert offer.

        Nothing started, so the failed text of the previous Error state is
        still the last thing to recover. The refusal used to replace that
        state outright while the offer had already been cleared at the top of
        `start_recording`, so one refused hotkey press -- typically "Model is
        still loading" right after a dictation -- left the tail of a failed
        streaming finalize reachable only through the whole-dictation
        re-paste, which pastes it on top of the prefix already in the
        document. The pending text stays on screen, with Copy and Insert
        acting on exactly it.
        """
        self._paint_status_keeping_offer("Error", detail)

    def _paint_status_keeping_offer(
        self,
        state: str,
        detail: str,
        *,
        compact: bool | None = None,
        about_insert: bool = False,
    ) -> None:
        """Write a status that is not a session result, keeping the offer.

        `_insert_action_text` is the text of an insert that failed, and the
        overlay's Insert button -- shown only by an Error state carrying
        `OVERLAY_ERROR_ACTION_INSERT` -- is the one entry point that pastes
        exactly that text (the tray re-paste pastes the whole dictation,
        which for a streaming tail lands on top of the prefix already in the
        document). Every status writer that is not itself a result therefore
        goes through here: the idle line, the hotkey notices, "Nothing to
        cancel." and "Transcription canceled.", the preload's start,
        progress, cancel and ready/failed lines, the tray's copy notices,
        the Edit and Retry refusals, and the re-paste refusals. Each of
        them used to paint plainly and hide the button while the text stayed
        pending, so a save, a resume, a Cancel press, a queue row's X, a
        finished preload, a tray copy or "No window to insert into" made the
        tail unrecoverable.

        The offer carries its own action. The insert paths that fail *after*
        the paste keystroke went out -- six raise sites of
        `TextMayHaveBeenPastedError` in `text_inserter.py`: four literal,
        one through the `combined_error` alias and one through the
        `_ClipboardContentionAfterPaste` subclass -- deliberately
        withhold Insert, because the text is most likely in the document
        already; a repaint that read
        the pending text alone upgraded that to an Insert button, and
        pressing it pasted the transcript a second time (measured through
        the overlay's own Insert and through a queued transcript's flush).
        `_insert_offer_may_have_pasted` is recorded beside the offer by the
        paths that create it and decides here: the text stays readable and
        copyable, the button stays hidden, and the wording says which of
        the two it is. It is the offer's own flag, not the per-attempt
        `_last_insert_may_have_pasted`, which the next insert resets: one
        flush pastes several queued transcripts, and a second paste that
        succeeded re-armed the Insert of the first, whose paste had gone
        out (measured: nine writers offering a duplicate paste), while a
        different transcript's post-paste failure hid the button of a tail
        that had never reached a window.

        Severity (lead's decision 2026-10-17): with an offer pending the
        status is painted over it, and its own kind decides the colour. A
        ``state`` of "Error" is a real failure -- a hotkey that did not
        register, a preload that failed, a setting that was not saved, a
        refused recording start -- and is painted as the red Error, the
        offer (transcript, Copy, Insert, "Still not inserted") kept intact:
        orange "Not inserted" hid it. Every other state is informational
        and keeps the orange warning, and so does an Error that is about
        the insert itself (``about_insert``: "No window to insert into",
        the re-paste refusals), because the transcript's own state is what
        it reports.
        """
        pending = self._insert_action_text
        if not pending:
            self._offer_painted = None
            if compact is None:
                self._overlay.set_state(state, detail)
            else:
                self._overlay.set_state(state, detail, compact=compact)
            return
        if self._insert_offer_may_have_pasted:
            painted = (
                f"{detail}\n\nPossibly inserted already -- check the target "
                f"window before inserting it again:\n{pending}"
            )
        else:
            painted = f"{detail}\n\nStill not inserted:\n{pending}"
        failure = state == "Error" and not about_insert
        self._paint_not_inserted(
            painted,
            pending,
            may_have_pasted=self._insert_offer_may_have_pasted,
            rows=self._insert_action_rows,
            entry=self._insert_action_entry,
            failure=failure,
        )
        # Only the informational paint is the poll's to refresh. A failure
        # painted over the offer is a result that must stay on screen until
        # something replaces it: remembered as the offer, the preload
        # progress poll refreshed it 600 ms later, which turned the red
        # refusal back into the orange progress line.
        self._offer_painted = None if failure else ("Error", painted)
        self._underlying_offer_error = detail if failure else None

    def _offer_painted_is_on_screen(self) -> bool:
        """True while the overlay still shows the painter's own refreshable offer.

        The preload progress poll must not repaint a Done or Error result,
        and the offer is an Error, so the poll has to tell the two apart: a
        result replaces the painter's text, an untouched offer matches it.
        A failure painted over the offer is not recorded (see
        `_paint_status_keeping_offer`), so it counts as a result.
        """
        painted = self._offer_painted
        return painted is not None and painted == (
            self._overlay.state,
            self._overlay.detail,
        )

    def _retire_insert_offer(self) -> None:
        """Drop the pending Insert offer, its flag and its painted record."""
        self._insert_offer_revision += 1
        self._insert_action_text = ""
        self._insert_action_fallback_result = None
        self._insert_action_rows = ()
        self._insert_action_entry = None
        self._insert_action_append = None
        self._insert_action_created_at = None
        self._insert_button_detail = None
        self._underlying_offer_error = None
        self._insert_offer_may_have_pasted = False
        self._offer_painted = None

    @QtCore.Slot(str)
    def on_overlay_detail_cleared(self, copy_text: str) -> None:
        """The overlay's Clear was pressed on a state offering `copy_text`.

        Clear on the pending offer dismisses it. The overlay's own clear
        wrote Idle without the controller learning of it, so the offer came
        straight back: the preload progress poll repainted it 600 ms after
        the press, and every later status writer re-offered it. Only the
        offer that was on screen is retired -- one hidden behind a later
        Error is kept: that Clear was aimed at the Error, not at an offer
        the user may have seen before it or never.
        """
        if copy_text and copy_text == self._insert_action_text:
            held = self._pending_repaste
            if held is not None and any(
                row is offered
                for row in held.offer_rows
                for offered in self._insert_action_rows
            ):
                # Clear withdraws this button press, leaving the queue
                # itself available for a later explicit F10.
                self._pending_repaste = None
            self._retire_insert_offer()

    def _capture_target_signature(
        self,
        fallback_window: int | None = None,
    ) -> FocusSignature | None:
        getter = getattr(self._window_focus_helper, "capture_target_signature", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                self._logger.exception("Failed to capture target focus signature")
                return None
        window = fallback_window
        if window is None:
            window = self._target_window_handle
        return (window, window, window) if window else None

    def _current_focus_signature(self) -> FocusSignature | None:
        getter = getattr(self._window_focus_helper, "get_focus_signature", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                self._logger.exception("Failed to read focus signature")
                return None
        foreground = self._current_foreground_window()
        return (foreground, foreground, foreground) if foreground else None

    _UNSET_TARGET = object()

    def note_foreground_window(self) -> None:
        """Record the current foreground before one of our own windows takes it.

        The tray menu calls `SetForegroundWindow` on its hidden host window as
        the notification-icon contract requires, so by the time a menu action
        runs the foreground is ours. Wired to the tray's `activated` signal,
        which fires first.
        """
        note = getattr(self._window_focus_helper, "note_foreground_window", None)
        if note is None:
            return
        try:
            note()
        except Exception:
            self._logger.debug("Could not note the foreground window", exc_info=True)

    def _insert_text_at_target(
        self,
        text: str,
        *,
        restore_focus: bool,
        copy_on_error: bool = True,
        show_overlay_error: bool = True,
        target_handle=_UNSET_TARGET,
        target_signature=_UNSET_TARGET,
        carries_offer: bool = False,
        keep_rows: Sequence[_UndeliveredInsert] = (),
        text_entry: TranscriptHistoryEntry | None = None,
        stream_append: _StreamAppend | None = None,
        recorded_after_paste: int | None = None,
        created_at: datetime | None = None,
    ) -> bool:
        """Paste ``text``; True when it was inserted.

        ``keep_rows`` are the listed rows the text is built from, which a
        paste whose keystroke went out must not drop as superseded.
        ``carries_offer`` is `_repaste_carries_offer`'s answer for it.
        ``text_entry`` is the history entry ``text`` belongs to, the whole
        of it or the dictation it is the tail of, for an offer this paints
        (`_insert_action_entry`); None when not known.
        ``recorded_after_paste`` is the delivered job's, for the doubtful
        rows this paste supersedes (`_note_paste_went_out`).
        """
        if not text.strip():
            return True
        handle = (
            self._target_window_handle
            if target_handle is self._UNSET_TARGET
            else target_handle
        )
        signature = (
            self._target_focus_signature
            if target_signature is self._UNSET_TARGET
            else target_signature
        )
        handle = handle or (signature[0] if signature else None)
        insertion_text = str(text)
        self._last_insert_may_have_pasted = False
        self._last_insert_error_text = ""
        self._last_insert_offered = False
        self._last_insert_foreground = None
        paste_foreground: int | None = None
        focus_guard = self._is_stream_target_active if not restore_focus else None
        try:
            if not handle:
                raise TextInsertionError(
                    "No window was captured for this transcript. Click into the "
                    "window you want the transcript in, then choose Insert."
                )
            if restore_focus:
                pending = self._pending_repaste
                if pending is not None and pending.after_stream:
                    pending = None
                previous_focus = (
                    self._current_focus_signature() if pending is not None else None
                )
                try:
                    restored = bool(
                        self._window_focus_helper.restore_target_window(handle)
                    )
                except Exception as exc:
                    self._logger.exception("Failed to restore target window focus")
                    raise TextInsertionError(
                        "Target window focus could not be restored; transcript was "
                        "not pasted into another window."
                    ) from exc
                paste_foreground = handle
                current_foreground = self._current_foreground_window()
                if not restored or (
                    current_foreground is not None and current_foreground != handle
                ):
                    raise TextInsertionError(
                        "Target window focus could not be restored; transcript was "
                        "not pasted into another window."
                    )
                if callable(
                    getattr(self._window_focus_helper, "get_focus_signature", None)
                ):
                    # The field selected after bringing the window forward
                    # gets the transcript, even if focus moved since recording.
                    signature = self._current_focus_signature()
                    if signature and signature[0] and signature[0] != handle:
                        raise TextInsertionError(
                            "Target window focus changed before insertion."
                        )
                    if signature and signature[0] == handle:
                        if pending is not None and (
                            not previous_focus or previous_focus[0] != handle
                        ):
                            # Multiple automatic pastes can take turns in front.
                            # Keep the user's latest field across that chain.
                            displaced = pending.displaced_focus
                            original_focus = (
                                displaced[0]
                                if displaced and previous_focus == displaced[1]
                                else previous_focus
                            )
                            self._pending_repaste = replace(
                                pending, displaced_focus=(original_focus, signature)
                            )

                        def focus_guard() -> bool:
                            return self._current_focus_signature() == signature

            insert_hwnd = self._target_insert_window(
                signature if signature and signature[0] == handle else None, handle
            )
            if (
                own_window_takes_pasted_text(
                    paste_foreground or self._current_foreground_window()
                )
                is False
            ):
                # Before the clipboard is touched: nothing would be inserted,
                # and a focused hotkey field would record Ctrl+V.
                raise TextInsertionError(
                    _OWN_WINDOW_WITHOUT_TEXT_FIELD_MESSAGE,
                    allow_clipboard_fallback=False,
                )
            self._text_inserter.insert_text_with_options(
                insertion_text,
                target_hwnd=insert_hwnd,
                paste_mode=self._settings.paste_mode,
                expected_foreground_hwnd=handle,
                # When the transcript should stay in the clipboard anyway,
                # skip the restore: a paste the target processes late then
                # still reads the transcript instead of the restored previous
                # clipboard content.
                restore_clipboard=not bool(
                    getattr(self._settings, "keep_transcript_in_clipboard", False)
                ),
                focus_guard=focus_guard,
            )
        except TextInsertionError as exc:
            # Two failure paths happen *after* the paste keystroke went out, so
            # the target may already hold the text. The streaming retry has to
            # know, or it offers the same words again and they land twice.
            may_have_pasted = isinstance(exc, TextMayHaveBeenPastedError)
            self._last_insert_may_have_pasted = may_have_pasted
            if may_have_pasted and carries_offer:
                # The pending offer's own re-paste, or the tray's re-paste of
                # the dictation the offer is the tail of: its text is now the
                # one most likely in the document, whatever a later,
                # unrelated insert does to the per-attempt flag above. Only
                # `_repaste` passes `carries_offer`: a queued transcript
                # that merely contained the tail's word used to mark it here.
                self._insert_offer_may_have_pasted = True
            if may_have_pasted:
                # The text is probably already in the document. Offering the
                # usual Insert action would paste it a second time, and
                # copying it over the clipboard is pointless when the paste
                # itself succeeded -- only the cleanup failed. Report it and
                # leave the transcript alone.
                self._logger.warning("Insertion reported a post-paste failure: %s", exc)
                self._last_insert_error_text = (
                    f"{exc} The text was most likely inserted; check the "
                    "target window before inserting it again."
                )
                if show_overlay_error:
                    # No Insert action (`may_have_pasted`): omitting it would
                    # leave Retry, which re-transcribes the last *failed*
                    # recording -- cleared only on the foreground ready path,
                    # so from a re-paste it can be an entirely different one
                    # and lands on top of the text just inserted. The edit
                    # reaches history and Copy; nothing pastes a text whose
                    # keystroke went out.
                    self._paint_not_inserted(
                        self._last_insert_error_text,
                        insertion_text,
                        may_have_pasted=True,
                        rows=keep_rows,
                        entry=text_entry,
                    )
                # The keystroke went out, so this is a paste like any other for
                # the doubtful rows before it: the text in front of it is as
                # stale as after a clean paste.
                self._note_paste_went_out(keep_rows, recorded_after_paste)
                return False
            allow_clipboard_fallback = bool(
                getattr(exc, "allow_clipboard_fallback", True)
            )
            copied = (
                copy_on_error and allow_clipboard_fallback and copy_text(insertion_text)
            )
            detail = str(exc)
            if copied:
                detail = f"{detail} Transcript copied to clipboard."
            elif copy_on_error:
                detail = (
                    f"{detail} Transcript saved to history; current "
                    "clipboard left untouched."
                )
            self._last_insert_error_text = detail
            if show_overlay_error:
                # Show what was transcribed: the text is otherwise invisible
                # until it is inserted again, which is exactly when the user
                # needs to see and be able to copy it.
                preview = insertion_text.strip()
                if preview:
                    detail = f"{detail}\n\n{preview}"
                # The transcription itself succeeded, so Retry (which
                # re-transcribes) has nothing to work with; offer inserting the
                # transcript again instead. Its rows, if any, are attached by
                # the caller, which knows them (`_last_insert_offered`).
                self._insert_offer_revision += 1
                self._insert_action_text = insertion_text
                self._insert_action_fallback_result = None
                self._insert_action_rows = ()
                self._insert_action_entry = text_entry
                self._insert_action_append = stream_append
                self._insert_action_created_at = created_at
                self._insert_offer_may_have_pasted = False
                self._last_insert_offered = True
                self._paint_not_inserted(
                    detail,
                    insertion_text,
                    may_have_pasted=False,
                    rows=keep_rows,
                    entry=text_entry,
                )
            self._logger.exception("Text insertion failed")
            return False
        self._last_insert_foreground = (
            paste_foreground or self._current_foreground_window()
        )
        self._note_paste_went_out(keep_rows, recorded_after_paste)
        self._logger.info(
            "text_insertion outcome=success chars=%d target_hwnd=%s "
            "restore_focus=%s paste_mode=%s",
            len(insertion_text),
            insert_hwnd,
            restore_focus,
            self._settings.paste_mode,
        )
        return True

    def _target_insert_window(
        self,
        signature: FocusSignature | None,
        handle: int | None,
    ) -> int | None:
        if signature is not None:
            _foreground, focus_hwnd, caret_hwnd = signature
            if caret_hwnd:
                return caret_hwnd
            if focus_hwnd:
                return focus_hwnd
        return handle

    def copy_last_transcript_to_clipboard(self) -> bool:
        if not self._last_transcript.strip():
            return False
        return copy_text(self._last_transcript)

    def repaste_last_transcript(self) -> None:
        """Insert what is still missing, else the last delivered text again.

        Tray action and optional global hotkey, into the currently focused
        window through the normal insertion path (paste-mode and clipboard
        semantics from settings, the modifier-release wait in the inserter).

        Transcripts whose paste failed come first: when any are listed (and
        not "possibly inserted", which is never pasted twice), this pastes
        all of them as one paste, oldest first; a "not in a text field" row
        only when it is the one waiting (`_repaste_rows`). Otherwise it
        pastes the last text that reached a window -- a queued result pasted
        in the background after the shown transcript, else the shown one.

        Allowed while a transcription is in flight, without touching the
        overlay that transcription owns (field report, 2026-10-01: the
        wave-13 refusal left the hotkey dead for as long as anything was
        transcribing, which on a slow machine with a queue was minutes).
        Allowed during an open batch capture too (owner's decision,
        2026-10-01). During a streaming recording or its pending finalize
        (owner's request 2026-10-09): into another window at once, into the
        stream's own window held until the stream has ended, and the tray
        says so. Refused, with the reason on the tray or the overlay, only
        while a recording starts or stops.
        """
        waiting = self._repaste_rows()
        if waiting:
            self._repaste(
                _join_transcripts([entry.text for entry in waiting]),
                display_entry=(waiting[0].history_entry if len(waiting) == 1 else None),
                undelivered=waiting,
            )
            return
        delivered = self._delivered_after_shown
        if delivered is not None:
            text, entry = delivered
            self._repaste(
                text,
                display_entry=entry,
                whole_entry=entry,
                whole_delivery=self._delivered_append_delivery,
                fallback_result=self._delivered_repaste_result,
                created_at=self._delivered_created_at,
            )
            return
        self._repaste_last_unless_possibly_inserted()

    def _repaste_last_unless_possibly_inserted(self) -> None:
        """Re-paste `_last_transcript`, unless its own paste may have landed.

        A paste whose keystroke went out is never pasted again: its row says
        "Possibly inserted, check the window", and pasting the same text from
        the fallback would put it in the document twice.
        """
        text = self._last_transcript
        held = self._shown_transcript_token
        if held is not None and any(
            job.token == held for job, _text in self._deferred_background_results
        ):
            # This very result is still in the paste queue -- the pace holds
            # it -- and pasting it now as well put it in the document twice.
            # Told through the tray: the overlay shows that result as Done.
            self._logger.info("repaste_skipped reason=queued token=%d", held)
            self.busy_overlay_error.emit(
                "The last transcript is about to be inserted; it is not "
                "inserted a second time."
            )
            return
        row = self._shown_transcript_row
        if (
            row is not None
            and row.may_have_pasted
            and any(row is entry for entry in self._undelivered_inserts)
        ):
            # By identity: another dictation with the same text whose paste
            # may have landed is a different paste, and refusing this one for
            # it left the shown transcript impossible to insert.
            self.show_overlay_error(_REPASTE_MAY_HAVE_LANDED_MESSAGE, about_insert=True)
            return
        self._repaste(
            text,
            whole_entry=self._last_history_entry,
            whole_delivery=self._shown_append_delivery,
            fallback_result=self._shown_repaste_result,
            created_at=self._shown_transcript_created_at,
        )

    def insert_failed_text(self) -> None:
        """Insert the text the overlay's Error state offered Insert for.

        That is the text of the insert that failed, and only that. A
        streaming finalize inserts only the tail past `committed_text` -- the
        rest is already in the document, pasted live -- and its Error state
        carries that tail as `copy_text`. The overlay's Insert used to be wired
        to `repaste_last_transcript`, which reads `_last_transcript`, the whole
        dictation: measured, the finalize inserted ' zweiter teil' and Insert
        then pasted 'erster teil zweiter teil' on top of the text already in
        the document. The batch case is unaffected either way, because there
        the failed insert and the last transcript are the same text -- which
        is also why the fallback below is safe.
        """
        if self._insert_action_text:
            rows = self._insert_action_rows
            if rows:
                remaining = self._still_insertable(rows)
                if remaining:
                    self._repaste(
                        _join_transcripts([row.text for row in remaining]),
                        offer_rows=remaining,
                    )
                return
            self._repaste(
                self._insert_action_text,
                fallback_result=self._insert_action_fallback_result,
                rowless_offer_revision=self._insert_offer_revision,
                created_at=self._insert_action_created_at,
            )
            return
        self._repaste_last_unless_possibly_inserted()

    _KEEP_DISPLAY = object()

    def _repaste(
        self,
        text: str,
        *,
        display_entry=_KEEP_DISPLAY,
        undelivered: Sequence[_UndeliveredInsert] = (),
        offer_rows: Sequence[_UndeliveredInsert] = (),
        whole_entry: TranscriptHistoryEntry | None = None,
        whole_delivery: object | None = None,
        fallback_result: _RepasteResult | None = None,
        rowless_offer_revision: int | None = None,
        announce_hold: bool = True,
        displaced_focus: tuple[FocusSignature | None, FocusSignature] | None = None,
        created_at: datetime | None = None,
    ) -> None:
        """Paste ``text`` into the focused window on the user's request.

        ``display_entry`` is given for a background delivery or waiting
        transcripts. Showing any result moves Copy and Edit to its own
        entry (None for a joined text, so Edit refuses). Another pending
        offer or an active session keeps its screen. ``undelivered`` are the
        listed rows the text was built from; a successful paste retires them.
        ``offer_rows`` are the overlay Insert's own rows: retired on success
        like them, without making this a queued paste (its failure still
        copies the text, as the Insert always did). A failure that paints the
        offer again hands it all of these rows, so its next Insert retires
        them too. ``rowless_offer_revision`` lets a held Insert refresh an
        edited offer that has no row, or drop it if the offer was replaced.
        ``fallback_result`` is the whole result F10 selected or offered after
        a refusal, independent of its text and History entry.
        ``announce_hold`` False: a held request run again, whose
        hold the user was told about already.
        """
        if fallback_result is not None and fallback_result.may_have_pasted:
            self.show_overlay_error(_REPASTE_MAY_HAVE_LANDED_MESSAGE, about_insert=True)
            return
        if not text.strip():
            self.show_overlay_error(
                "No transcript available to insert yet.", about_insert=True
            )
            return
        what = (
            "the transcripts that were not inserted"
            if undelivered
            else "the last transcript again"
        )
        # Allowed during an open batch capture (owner's decision,
        # 2026-10-01): the paste goes to the current focus with its own
        # target, leaves the recording's target snapshot alone and reports
        # through the tray, as during a transcription in flight.
        if self._recording_start_in_progress or self._recording_stop_in_progress:
            # The start or stop is taking the recording's target snapshot,
            # and a paste then races it.
            message = (
                f"Wait for the recording to start or stop before inserting {what}."
            )
            hint = self._undelivered_hint()
            if hint:
                message = f"{message} {hint}"
            self.show_overlay_error(message, about_insert=True)
            return
        # The tray and overlay resolve to the user's last other window. A
        # queued paste may have raised another window since this request. Use
        # the previous field only while the app-selected field is still active.
        signature = self._current_focus_signature()
        if displaced_focus and signature == displaced_focus[1]:
            signature = displaced_focus[0]
        else:
            displaced_focus = None
        if self._stream_still_delivering() and self._repaste_shares_stream_window(
            signature
        ):
            # Live inserts write at that caret while the microphone is open,
            # and a pending finalize still inserts its tail past the text
            # already there: a paste now would land inside the streamed
            # words or in front of the tail. Held until the stream has ended
            # (owner's request 2026-10-09: it was refused, and the user had
            # to press it again), then pasted at whatever has the focus.
            self._pending_repaste = _PendingRepaste(
                text=text,
                display_entry=display_entry,
                undelivered=tuple(undelivered),
                offer_rows=tuple(offer_rows),
                whole_entry=whole_entry,
                whole_delivery=whole_delivery,
                fallback_result=fallback_result,
                rowless_offer_revision=rowless_offer_revision,
                after_stream=True,
                created_at=created_at,
            )
            self._logger.info("repaste_held reason=streaming rows=%d", len(undelivered))
            if announce_hold:
                held = (
                    "The transcripts that were not inserted will be inserted"
                    if undelivered
                    else "The last transcript will be inserted again"
                )
                self.show_overlay_error(
                    f"{held} when the streaming dictation into this window has "
                    "finished.",
                    about_insert=True,
                )
            return
        wait_s = self._paste_pace_wait_s()
        if wait_s > 0.0:
            # Through the pace like every other paste: a second paste inside
            # the previous one's restore window overwrites a clipboard a late
            # reader has not read yet. Nothing waits on the Qt thread; the
            # timer runs it, after the results the pace holds.
            self._pending_repaste = _PendingRepaste(
                text=text,
                display_entry=display_entry,
                undelivered=tuple(undelivered),
                offer_rows=tuple(offer_rows),
                whole_entry=whole_entry,
                whole_delivery=whole_delivery,
                fallback_result=fallback_result,
                rowless_offer_revision=rowless_offer_revision,
                displaced_focus=displaced_focus,
                created_at=created_at,
            )
            self._logger.info(
                "repaste_paced wait_ms=%d rows=%d", _pace_ms(wait_s), len(undelivered)
            )
            self._paste_pace_timer.start(_pace_ms(wait_s))
            return
        target = signature[0] if signature else None
        if not target:
            # `show_overlay_error` reveals the overlay itself on its paint
            # road and must not on its tray road; a second reveal here
            # restarted the timer and, during a session, brought a
            # "Listening" overlay to the front for an error the tray carried.
            self.show_overlay_error(
                "No window to insert into. Click into the window you want the "
                "transcript in, then try again.",
                about_insert=True,
            )
            return
        # An accepted request replaces the old one even when it can send now.
        self._pending_repaste = None
        # A foreground transcription in flight owns the overlay: the paste
        # goes out, and its outcome reaches the tray instead of painting over
        # "Processing" (the wave-13 reach lens saw "Done" with an older text
        # replace it, and a failed paste paint "Error" over it).
        session = self._overlay_session_active()
        rows = [*undelivered, *offer_rows]
        if fallback_result is None and len(rows) == 1:
            fallback_result = rows[0].fallback_result
        included_results: set[_RepasteResult] = set()
        for row in rows:
            included_results.update(row.included_results)
            if row.fallback_result is not None:
                included_results.add(row.fallback_result)
        if rows:
            # A joined retry remains one paste. If it misses again, its
            # new row stays in capture order with other waiting results.
            created_at = min((row.created_at for row in rows), key=datetime.timestamp)
        elif created_at is None:
            created_at = datetime.now().astimezone()
        # Decided before the paste: a successful one retires its rows.
        carried = self._repaste_carries_offer(
            rows=rows,
            rowless_offer_revision=rowless_offer_revision,
            whole_delivery=whole_delivery,
            fallback_result=fallback_result,
        )
        # A refused stream ending can have no queue row. Keep its only
        # recovery action if a different result's retry fails.
        keep_stream_offer = not carried and self._stream_ending_has_only_its_offer()
        # The entry the text belongs to, for an offer a failure paints: a
        # background delivery's or a row's, the shown transcript's, or the
        # pending offer's own (its Insert, a streaming tail included).
        if display_entry is not self._KEEP_DISPLAY:
            text_entry = display_entry
        elif whole_entry is not None:
            text_entry = whole_entry
        elif rows:
            # A join has no single owner, even if its words happen to
            # match the entire transcript still shown on screen.
            text_entry = rows[0].history_entry if len(rows) == 1 else None
        elif rowless_offer_revision is not None or carried:
            text_entry = self._insert_action_entry
        else:
            text_entry = None
        append = None
        if len(rows) == 1 and rows[0].text == text:
            append = rows[0].stream_append
        elif carried and not rows and text == self._insert_action_text:
            append = self._insert_action_append
        inserted = self._insert_text_at_target(
            text,
            stream_append=append,
            restore_focus=True,
            # Waiting transcripts are queued pastes: like every queued paste
            # a failure leaves the user's clipboard alone; the text is in
            # history and stays listed.
            copy_on_error=not undelivered,
            show_overlay_error=not (session or keep_stream_offer),
            target_handle=target,
            target_signature=signature,
            carries_offer=carried,
            keep_rows=rows,
            text_entry=text_entry,
            created_at=created_at,
        )
        if not inserted:
            if self._last_insert_offered:
                # The failure painted the offer for this text: it covers the
                # same rows, so its Insert retires them on success instead of
                # leaving them listed for the re-paste to paste once more.
                self._insert_action_rows = tuple(rows)
                if not rows:
                    self._insert_action_fallback_result = fallback_result
            if self._last_insert_may_have_pasted:
                if fallback_result is not None:
                    included_results.add(fallback_result)
                for result in included_results:
                    result.may_have_pasted = True
                # An older verdict cannot say whether this repeat landed.
                # Its recovery action could send the same text again.
                for check_id, check in list(self._paste_checks.items()):
                    if check.fallback_result in included_results:
                        del self._paste_checks[check_id]
                for entry in self._undelivered_inserts:
                    if entry.fallback_result in included_results or any(
                        entry is row for row in rows
                    ):
                        entry.may_have_pasted = True
                # An immediate stream tail can offer Insert without a row
                # or a delivery check. Keep the existing fallback for that
                # case, without matching a known delivery to equal words
                # from a separate dictation.
                if fallback_result is None and (
                    append or (carried and self._insert_action_append and not rows)
                ):
                    whole = append.whole if append else text
                    if self._delivered_after_shown == (whole, text_entry):
                        self._delivered_after_shown = None
                    if (self._last_transcript, self._last_history_entry) == (
                        whole,
                        text_entry,
                    ):
                        self._shown_transcript_row = (
                            rows[0]
                            if rows
                            else self._record_undelivered_insert(
                                whole,
                                may_have_pasted=True,
                                created_at=created_at,
                                history_entry=text_entry,
                            )
                        )
                if rows or included_results:
                    self._update_queue_overlay()
            if session or keep_stream_offer:
                self.show_overlay_error(self._last_insert_error_text, about_insert=True)
            else:
                self._reveal_overlay_result(is_error=True)
            return
        displayed = append.whole if append else text
        self._retire_undelivered(rows, retire_receipts=True)
        if carried:
            self._retire_insert_offer()
        # Each pasted row's results with their entries, for a doubtful row
        # (`_UndeliveredInsert.parts`): without them a joined F10 that the
        # check reports listed `(None, joined text)`, which no edit reached.
        # Carry parts only when they make up this actual paste.
        if not rows and fallback_result is not None:
            row_parts = fallback_result.group_parts
        else:
            row_parts = tuple(part for row in rows for part in row.parts)
        # A joined paste has no single transcript to rewrite. For one
        # ordinary transcript, bind later edits to this retry's clipboard
        # sequence, including when Insert did not take the shown pair.
        kept_entry = text_entry
        if row_parts:
            kept_entry = row_parts[0][0] if len(row_parts) == 1 else None
        if append or (
            kept_entry is not None and kept_entry.text.strip() == text.strip()
        ):
            self._retain_stream_text(
                displayed,
                kept_entry,
                getattr(self._text_inserter, "last_kept_paste", None),
            )
        if (
            _join_transcripts([part for _entry, part in row_parts]).strip()
            != text.strip()
        ):
            row_parts = ()
        if self._streaming_recording:
            # Into another window: the stream's next live insert would
            # overwrite the clipboard that window may still read from
            # (`_stream_live_insert_held`).
            self._stream_waits_for_paste_pace = True
        owns_shown_result = not session and not self._insert_action_text
        delivery = append.delivery if append else whole_delivery
        if owns_shown_result:
            # A held F10 may return here after a newer result took the
            # overlay. Install its own Edit target with the text it shows.
            self._set_last_transcript(displayed, text_entry, created_at=created_at)
            if fallback_result is not None:
                self._shown_repaste_result = fallback_result
            fallback_result = self._shown_repaste_result
            self._shown_append_delivery = delivery
        elif display_entry is not self._KEEP_DISPLAY:
            self._transcript_delivery_revision += 1
            self._delivered_after_shown = (displayed, text_entry)
            self._delivered_created_at = created_at
            self._delivered_append_delivery = delivery
            if fallback_result is None:
                fallback_result = _RepasteResult()
            self._delivered_repaste_result = fallback_result
        if not session:
            # A rowless Insert confirms the offered suffix. Edit and F10
            # still use the whole result. Any other offer stays on screen.
            detail = (
                text if carried and rowless_offer_revision is not None else displayed
            )
            self._paint_status_keeping_offer("Done", detail)
            self._reveal_overlay_result(is_error=False)
        # A new display can replace older fallbacks. Keep only origins still
        # reachable apart from the check's own result, so repeated groupings
        # do not retain a chain of previous retry results.
        included_results.intersection_update(
            (
                self._shown_repaste_result,
                self._delivered_repaste_result,
                self._insert_action_fallback_result,
            )
        )
        if fallback_result is not None:
            included_results.discard(fallback_result)
        self._check_paste_target(
            self._paste_check(
                text,
                text_entry,
                created_at=created_at,
                identity="The transcript was",
                background=session,
                owns_shown_result=owns_shown_result,
                parts=row_parts,
                stream_append=append,
                whole_delivery=whole_delivery,
                fallback_result=fallback_result,
                included_results=frozenset(included_results),
            ),
            tone_if_refused=False,
        )

    def show_overlay_notice(self, message: str) -> None:
        """Confirm a completed action on the overlay and return to Idle.

        Tray actions have no other feedback surface, so a copy that silently
        succeeds is indistinguishable from one that did nothing.
        """
        if self._overlay_session_active():
            return
        self._paint_status_keeping_offer("Done", str(message))
        self._reveal_overlay_result(is_error=False)
        QtCore.QTimer.singleShot(OVERLAY_NOTICE_MS, self.show_idle_status)

    def show_overlay_error(self, message: str, *, about_insert: bool = False) -> None:
        """Surface a transient error on the overlay without exposing the
        overlay widget to callers (kept so main.py does not reach into
        ``_overlay`` directly).

        Through the offer-keeping painter: "No window to insert into" is
        what the overlay's own Insert answers when the user has not clicked
        into a document yet, and painted plainly it hid the button the user
        was about to press again. ``about_insert`` marks such an answer of
        the insert path: over a pending offer it stays the orange warning,
        where any other error is the red Error
        (`_paint_status_keeping_offer`).

        Never over a live session. Painted while a recording or a
        transcription owned the overlay, an unrelated refusal -- the opacity
        slider's save refused by a locked `settings.json` mid-dictation --
        replaced "Listening" with "Error" while the microphone kept recording
        underneath, and in batch mode nothing repaints "Listening" before the
        stop (the wave-12 reach lens). Such an error goes to the tray, the
        surface that survives a live session, as a queued job's failure does.
        """
        text = str(message)
        if self._overlay_session_active():
            self._logger.warning("overlay_error_while_session_active %s", text)
            self.busy_overlay_error.emit(text)
            return
        self._paint_status_keeping_offer("Error", text, about_insert=about_insert)
        self._reveal_overlay_result(is_error=True)

    def _reveal_overlay_result(self, *, is_error: bool) -> None:
        """Bring the overlay to the foreground after a finished transcription.

        A floating (non-pinned) overlay can sit behind other windows and, being
        a tool window, is not reachable via Alt+Tab. Reveal it briefly on
        success so the result is seen, and for longer on errors/insert failures
        so the transcript can still be copied from the overlay.
        """
        duration = OVERLAY_ERROR_REVEAL_MS if is_error else OVERLAY_RESULT_REVEAL_MS
        try:
            self._overlay.reveal_temporarily(duration)
        except Exception:
            self._logger.exception("Failed to reveal overlay for result")

    def bring_overlay_to_front(self) -> None:
        """Manually bring the overlay to the foreground (tray action).

        Reliable escape hatch when the overlay is floating and hidden behind
        another window; reuses the longer reveal window so there is time to act.
        """
        try:
            self._overlay.reveal_temporarily(OVERLAY_ERROR_REVEAL_MS)
        except Exception:
            self._logger.exception("Failed to bring overlay to front")

    def edit_last_transcript(self, parent=None) -> bool:
        current_text = self._last_transcript.strip()
        if not current_text:
            self._paint_status_keeping_offer(
                "Error", "No transcript available to edit."
            )
            return False
        # The entry is read beside the text it belongs to, before the dialog:
        # `get_text` runs a modal `exec()`, a nested Qt loop that keeps
        # delivering transcription results, and each one moves both fields.
        # Read afterwards, the entry was the newer dictation's, and the edit
        # of the text the dialog had offered was written onto it.
        entry = self._last_history_entry
        if entry is None:
            self._paint_status_keeping_offer(
                "Error",
                "No saved history entry is available for this transcript.",
            )
            return False

        from .transcript_edit_dialog import TranscriptEditDialog

        next_text = TranscriptEditDialog.get_text(parent, current_text)
        if next_text is None or next_text == current_text:
            return False

        try:
            updated = self._history_store.update_entry_text(entry, next_text)
        except Exception as exc:
            # A store that could not read its file refuses to write it
            # (`persistence.StoreUnavailableError`), and that refusal arrives
            # here on the Qt thread. Unguarded it escaped into the slot, whose
            # traceback goes to a stderr a windowed build does not have: the
            # Edit button did nothing at all, twice in a row, with no way to
            # tell a refusal from a broken button. Painted like the two
            # refusals above, so a pending insert offer survives it.
            self._logger.exception("Failed to save the edited transcript")
            self._paint_status_keeping_offer("Error", str(exc))
            return False
        if updated <= 0:
            self._paint_status_keeping_offer(
                "Error",
                "The saved history entry could not be updated.",
            )
            return False

        shown_followed, offer = self._follow_transcript_edit(
            entry, edited_entry(entry, next_text), follow_kept_clipboard=True
        )
        if not shown_followed:
            # A result delivered while the dialog was open owns the overlay
            # and the Copy/Edit pair now; the edit is saved in history and
            # must neither repaint that result nor take the pair back.
            self._logger.info(
                "transcript_edit_saved_behind_newer_result chars=%d",
                len(next_text.strip()),
            )
            return True
        # The edited transcript is what the re-paste pastes again, as it was
        # when the edit went through `_set_last_transcript`.
        self._delivered_after_shown = None
        if not self._overlay_session_active():
            # A recording started while the dialog was open owns the overlay;
            # the confirmation must not paint over "Listening".
            self._paint_after_edit(offer)
        return True

    def _stream_retention_pending(self) -> bool:
        retained = self._retained_stream
        return retained is not None and self._text_inserter.kept_paste_pending(
            retained[1]
        )

    def on_history_entry_edited(
        self,
        original: TranscriptHistoryEntry,
        updated: TranscriptHistoryEntry,
    ) -> None:
        """A history editor saved ``updated`` over ``original``.

        Called by the History dialog and the Settings History tab after
        their store write. What still waits to be inserted from that entry
        follows the edit (`_follow_transcript_edit`). The overlay is
        repainted only where it shows the old text -- the offer or the shown
        transcript -- and never over a live session.
        """
        offer_before = self._insert_action_text
        shown_before = self._last_transcript
        state = self._overlay.state
        detail = self._overlay.detail
        copy_text = getattr(self._overlay, "copy_text", None)
        shown_followed, offer = self._follow_transcript_edit(original, updated)
        if self._overlay_session_active():
            return
        showed_offer = bool(offer) and state == "Error" and copy_text == offer_before
        showed_transcript = (
            shown_followed and state == "Done" and detail == shown_before
        )
        if showed_offer or showed_transcript:
            self._paint_after_edit(offer)

    def _paint_after_edit(self, offer: str) -> None:
        """Confirm an edit of the shown transcript, with what became of the
        offer (`_follow_transcript_edit`); a pending offer stays on screen
        with its Insert, now for the edited text."""
        if offer == "followed":
            self._paint_status_keeping_offer("Done", "Transcript edited.")
        elif offer == "kept":
            self._paint_status_keeping_offer(
                "Done",
                "Transcript edited in history. The edit changed words already "
                "in the window, so Insert still inserts the part that was "
                "missing before the edit.",
            )
        else:
            # Not a session result: the overlay Edit button's confirmation
            # (there is no tray Edit action), painted plainly, hid a pending
            # offer exactly as the refusals above did.
            self._paint_status_keeping_offer(
                "Done", self._last_transcript, compact=False
            )

    def _follow_transcript_edit(
        self,
        original: TranscriptHistoryEntry,
        updated: TranscriptHistoryEntry,
        *,
        follow_kept_clipboard: bool = False,
    ) -> tuple[bool, str]:
        """Make what still waits to be inserted from ``original`` paste ``updated``.

        Owner's rule 2026-10-09: a result is normally inserted right after
        it is transcribed, so an edit matters for insertion only while it
        was not -- a result still in the paste queue, a waiting-insert row,
        the Insert offer. Each of those follows the edit, and so do the
        shown transcript (Copy, the re-paste fallback, Edit) -- also when it
        is a coalesced row's joined text, which has no entry of its own --
        and the last background delivery (the re-paste). Entries match by
        value, as the store's own `update_entry` does: a history editor
        holds a copy read back from the file.

        Nothing here pastes. A row whose keystroke may have gone out takes
        the edited text for its label and stays unpastable, and the shown
        transcript keeps its row and its queued token, so the re-paste
        fallback still refuses or skips it exactly as before the edit.

        Returns whether the shown transcript followed, and what became of
        the offer: "followed"; "retired" when the edit removed the part that
        was missing; "kept" when it changed words a streaming finalize had
        already inserted, so the missing part can no longer be told; ""
        when the offer is not this entry's.
        """
        new_text = updated.text.strip()

        def is_original(entry: TranscriptHistoryEntry | None) -> bool:
            return entry is not None and entry == original

        def edited_parts(
            parts: tuple[tuple[TranscriptHistoryEntry | None, str], ...],
        ) -> tuple[tuple[TranscriptHistoryEntry | None, str], ...]:
            return tuple(
                (updated, new_text) if is_original(entry) else (entry, part)
                for entry, part in parts
            )

        held = self._pending_repaste
        edited_groups: dict[_RepasteResult | None, str] = {}
        for result in {
            self._shown_repaste_result,
            self._delivered_repaste_result,
            self._insert_action_fallback_result,
            held.fallback_result if held is not None else None,
        }:
            if result is not None and any(
                is_original(entry) for entry, _part in result.group_parts
            ):
                result.group_parts = edited_parts(result.group_parts)
                edited_groups[result] = _join_transcripts(
                    [part for _entry, part in result.group_parts]
                )
        if held is not None and is_original(held.whole_entry):
            self._pending_repaste = replace(
                held,
                text=new_text,
                whole_entry=updated,
                display_entry=(
                    updated if is_original(held.display_entry) else held.display_entry
                ),
            )
        elif held is not None and held.fallback_result in edited_groups:
            self._pending_repaste = replace(
                held, text=edited_groups[held.fallback_result]
            )
        old_shown = self._last_transcript
        shown_row = self._shown_transcript_row
        shows_joined_row = False
        changed_rows: list[_UndeliveredInsert] = []
        removed_rows: list[_UndeliveredInsert] = []
        for row in self._undelivered_inserts:
            if not any(is_original(entry) for entry, _part in row.parts):
                continue
            if row.stream_append is not None:
                tail = edited_append_tail(
                    row.stream_append.prefix, original.text, row.text, new_text
                )
                if not tail:
                    if not row.may_have_pasted:
                        # A held Insert can still refer to this object after
                        # it leaves the queue. It must not replay the old tail.
                        row.text = ""
                        removed_rows.append(row)
                    continue
                row.text = tail
                row.stream_append = replace(row.stream_append, whole=new_text)
                row.parts = ((updated, tail),)
                changed_rows.append(row)
                continue
            if row is shown_row and row.text == old_shown.strip():
                shows_joined_row = self._last_history_entry is None
            row.parts = edited_parts(row.parts)
            row.text = _join_transcripts([part for _entry, part in row.parts])
            changed_rows.append(row)
        # A paste whose target check still runs becomes a row on a "not a
        # text field" verdict, built from the check's copy: it takes the
        # edit too, or that row kept the old text and no later edit
        # reached it.
        for check_id, check in list(self._paste_checks.items()):
            check_parts = check.parts or ((check.history_entry, check.text.strip()),)
            if not any(is_original(entry) for entry, _part in check_parts):
                continue
            if check.stream_append is not None:
                tail = edited_append_tail(
                    check.stream_append.prefix, original.text, check.text, new_text
                )
                if not tail:
                    del self._paste_checks[check_id]
                    continue
                self._paste_checks[check_id] = replace(
                    check,
                    text=tail,
                    stream_append=replace(check.stream_append, whole=new_text),
                    overlay_shown=(
                        ("Done", new_text)
                        if check.overlay_shown == ("Done", old_shown)
                        else check.overlay_shown
                    ),
                    history_entry=updated,
                    parts=((updated, tail),) if check.parts else (),
                )
                continue
            check_parts = edited_parts(check_parts)
            self._paste_checks[check_id] = replace(
                check,
                text=_join_transcripts([part for _entry, part in check_parts]),
                history_entry=(
                    updated if is_original(check.history_entry) else check.history_entry
                ),
                parts=check_parts if check.parts else (),
            )
        retained = self._retained_stream
        if retained is not None and is_original(retained[0]):
            self._retained_stream = (updated, retained[1])
            if self._settings.keep_transcript_in_clipboard and (
                follow_kept_clipboard or self._stream_retention_pending()
            ):
                self._text_inserter.keep_full_transcript(new_text, retained[1])
        queued = 0
        retired = []
        for index, (job, _pending_text) in enumerate(self._deferred_background_results):
            if not is_original(job.history_entry):
                continue
            job.history_entry = updated
            insertion = new_text
            if job.stream_tail_for:
                # Already inserted words cannot be rewritten by an append.
                # If the edit no longer has that prefix, retire automatic
                # delivery rather than guessing or sending the entire edit.
                tail = edited_append_tail(
                    job.stream_prefix, original.text, _pending_text, new_text
                )
                if not tail:
                    self._retain_stream_text(
                        new_text, updated, job.stream_prefix_kept_paste
                    )
                    retired.append(job.token)
                    if tail is None:
                        self.busy_overlay_error.emit(
                            "The edit changed text already in the window. "
                            "No automatic append was made. Check the window."
                        )
                    continue
                insertion = tail
                job.stream_tail_for = new_text
            self._deferred_background_results[index] = (job, insertion)
            queued += 1
        for token in retired:
            self._finish_transcription_job(token)
        delivered = self._delivered_after_shown
        delivered_followed = False
        if delivered is not None:
            delivered_group = edited_groups.get(self._delivered_repaste_result)
            if delivered_group is not None:
                self._delivered_after_shown = (delivered_group, delivered[1])
                delivered_followed = True
            elif is_original(delivered[1]):
                self._delivered_after_shown = (new_text, updated)
                delivered_followed = True
        shown_followed = is_original(self._last_history_entry)
        shown_group = edited_groups.get(self._shown_repaste_result)
        # Not through `_set_last_transcript`: its setter forgets the shown
        # transcript's row and queued token, and the re-paste fallback reads
        # both to never paste that dictation twice.
        if shown_followed:
            self._shown_transcript = new_text
            self._last_history_entry = updated
        elif shown_group is not None:
            self._shown_transcript = shown_group
            shown_followed = True
        elif shows_joined_row:
            # The shown transcript is a coalesced row's joined text, with no
            # entry of its own: Copy yields the row as edited (owner's rule
            # 2026-10-09). Edit still refuses there -- no single entry.
            self._shown_transcript = shown_row.text
            shown_followed = True
        if shown_followed or delivered_followed:
            self._transcript_delivery_revision += 1
        offer = ""
        pending = self._insert_action_text
        offer_rows = self._insert_action_rows
        offer_group = edited_groups.get(self._insert_action_fallback_result)
        if removed_rows:
            self._retire_undelivered(removed_rows)
            if any(row is removed for row in offer_rows for removed in removed_rows):
                self._insert_action_rows = offer_rows = self._still_insertable(
                    offer_rows
                )
                if not offer_rows:
                    self._retire_insert_offer()
                    pending = ""
                    offer = "retired"
                else:
                    changed_rows.extend(offer_rows)
        if pending and offer_rows:
            if any(row is changed for row in offer_rows for changed in changed_rows):
                self._insert_action_text = _join_transcripts(
                    [row.text for row in offer_rows]
                )
                offer = "followed"
        elif pending and offer_group is not None:
            self._insert_action_text = offer_group
            offer = "followed"
        elif pending and is_original(self._insert_action_entry):
            # A row-less offer follows its own dictation only: a streaming
            # tail of it, or all of it after a failed re-paste. Matched
            # against the shown transcript instead, a failed F10 of another
            # dictation's "okay." was retargeted to a fragment of the shown
            # "Alles okay." edit.
            self._insert_action_entry = updated
            append = self._insert_action_append
            if append is not None:
                self._insert_action_append = replace(append, whole=new_text)
                tail = edited_append_tail(
                    append.prefix, original.text, pending, new_text
                )
            else:
                tail = retarget_tail(original.text, new_text, pending)
            if tail:
                self._insert_action_text = tail
                offer = "followed"
            elif tail == "":
                self._retire_insert_offer()
                offer = "retired"
            elif append is not None or tail_prefix(original.text, pending) is not None:
                offer = "kept"
        if changed_rows:
            self._update_queue_overlay()
        self._logger.info(
            "transcript_edit_followed rows=%d queued=%d shown=%s offer=%s",
            len(changed_rows),
            queued,
            shown_followed,
            offer or "none",
        )
        return shown_followed, offer

    def _retry_settings(self) -> tuple[AppSettings, str, str]:
        """What a retry of the slot's recording runs under, the overlay
        text that says so, and the language the recording was made in when
        the retry cannot use it ("" otherwise).

        The engine and model are the current ones -- a user switches provider
        after a provider failure and retries -- but the language is the one
        the recording was made in (owner decision 2026-10-17; it used to be
        the selection of the moment). Two cases keep the selection: a
        recording this process has no language for (the store refused its
        write, an id from an earlier run), and a language the current engine
        and model do not offer. Passed on, the latter would reach the
        provider's own normalization, which picks a stand-in -- for Cohere
        German; the selection is one
        the user picked for the engine in use, and where the saved selection is
        not offered either, the engine's first language
        (`_language_a_retry_runs_in`). The overlay says which applied.
        """
        settings = replace(_settings_with_displayed_local_language(self._settings))
        recording_id = self._last_failed_recording_id
        recorded = self._recorded_language_by_recording_id.get(recording_id, "")
        if not recorded:
            return settings, "Retrying transcription with current settings...", ""
        settings, pinned = self._pin_recorded_language(settings, recorded, recording_id)
        recorded_label = LANGUAGE_MODE_LABELS.get(recorded, recorded)
        if pinned:
            return (
                settings,
                (
                    "Retrying transcription with the current engine and model "
                    f"(recorded language: {recorded_label})..."
                ),
                "",
            )
        runs_label = LANGUAGE_MODE_LABELS.get(
            settings.language_mode, settings.language_mode
        )
        selected = self._settings.language_mode
        if settings.language_mode == selected:
            outcome = f"using the selected language ({runs_label})"
        else:
            # A saved selection this engine does not offer either: the one
            # that runs is the engine's first (`_language_a_retry_runs_in`).
            selected_label = LANGUAGE_MODE_LABELS.get(selected, selected)
            outcome = (
                f"the selected language ({selected_label}) is not offered "
                f"either, so using {runs_label}"
            )
        return (
            settings,
            (
                "Retrying transcription with the current engine and model, which "
                f"do not offer the recorded language ({recorded_label}); "
                f"{outcome}..."
            ),
            recorded,
        )

    def _language_a_retry_runs_in(
        self, settings: AppSettings, recorded: str
    ) -> tuple[str, bool]:
        """The language a retry of a recording made in `recorded` runs in under
        the engine and model `settings` select, and whether that is `recorded`.

        Batch, the only mode a retry runs in. The recorded language where the
        engine and model offer it; otherwise the language selected now; and
        where that is not offered either -- a saved selection stays saved when
        the engine is switched, and the overlay's language menu shows the
        first language of the new list instead (`OverlayUI.set_language_options`)
        -- the first language of the list, the overlay's own rule. The language
        that is named is then the one the provider receives, and its own
        normalization has nothing left to substitute: a stale "af" on Deepgram
        nova-2 was named Afrikaans in the note while the provider ran Auto.
        """
        offered = language_modes_for_selection(
            settings.engine, self._selected_model_name(settings), "batch"
        )
        if recorded in offered:
            return recorded, True
        selected = settings.language_mode
        return (selected if selected in offered else offered[0]), False

    def _pin_recorded_language(
        self, settings: AppSettings, recorded: str, recording_id: str
    ) -> tuple[AppSettings, bool]:
        """`settings` transcribing in the language a recording was made in, and
        True -- or, when the engine and model selected now do not offer that
        language, `settings` with the language that runs instead
        (`_language_a_retry_runs_in`), and False.

        The one rule both roads of a retry share, the in-process one
        (`_retry_settings`) and the one after a restart
        (`transcribe_unfinished_recording`). A language the engine does not
        offer is never passed on: the provider's own normalization would
        substitute one -- for Cohere German -- and a wrong
        transcript in History is worse than the language the user selected
        for this engine, which is what stays. Logged, once per decision.
        """
        language, recorded_offered = self._language_a_retry_runs_in(settings, recorded)
        if not recorded_offered:
            self._logger.info(
                "retry_recorded_language_not_offered recording_id=%s language=%s "
                "engine=%s model=%s using=%s",
                recording_id,
                recorded,
                settings.engine,
                self._selected_model_name(settings),
                language,
            )
        return replace(settings, language_mode=language), recorded_offered

    def _request_identity(
        self, settings: AppSettings, credentials_generation: int
    ) -> tuple[_TranscriberIdentity, str, int]:
        """What a provider receives for one batch request: everything its
        runtime is built from, the language it is asked for and the
        credentials it signs with. Two retries of one recording that agree on
        all three are the same request."""
        return (
            self._transcriber_identity(settings),
            settings.language_mode,
            credentials_generation,
        )

    def _live_jobs_of_the_slot(self) -> list[_TranscriptionJob]:
        """The jobs still working on the retry slot's recording.

        The recording is the slot's own: the same audio bytes under the same
        recording id, which is how `_retire_retry_audio_delivered_by` tells a
        failure's retry from any other delivery. A job being stopped does not
        count -- the user cancelled it, or a retry with other settings
        replaced it -- and neither does a finished result waiting for its
        paste, whose delivery retires the slot.
        """
        slot = (self._last_failed_wav_bytes, self._last_failed_recording_id)
        jobs = []
        for job in self._jobs.values():
            if job.aborting or job.insertion_deferred:
                continue
            payload = self._request_audio_by_token.get(job.token)
            if payload is not None and (payload[0], job.source_recording_id) == slot:
                jobs.append(job)
        return jobs

    def _running_retry_of_the_slot(
        self, settings: AppSettings
    ) -> _TranscriptionJob | None:
        """The job still working on the retry slot's recording with the very
        request `settings` would send (`_request_identity`), if there is one.

        Engine and model are part of the request, and so are the vocabulary,
        region, endpoint, key and language: a retry the user changed one of is
        not what the running one was sent with, and waiting for that one would
        be the wrong answer.
        """
        wanted = self._request_identity(settings, self._credentials_generation)
        for job in self._live_jobs_of_the_slot():
            if (
                self._request_identity(job.settings, job.credentials_generation)
                == wanted
            ):
                return job
        return None

    def retry_last_transcription(self) -> bool:
        with contextlib.ExitStack() as reservation:
            if self._last_failed_recording_id:
                try:
                    reservation.enter_context(
                        self._history_store.reserve_retry(
                            self._last_failed_recording_id
                        )
                    )
                except OSError:
                    self.busy_overlay_error.emit(
                        "This recording is already being transcribed or recovered."
                    )
                    return False
            return self._retry_reserved_recording(reservation)

    def _retry_reserved_recording(self, reservation: contextlib.ExitStack) -> bool:
        # Import publishes its result before releasing the ID. Check it
        # under our reservation, even when Qt has not delivered the signal.
        offered = (self._last_failed_wav_bytes, self._last_failed_recording_id)
        self._retire_imported_failures()
        if offered != (self._last_failed_wav_bytes, self._last_failed_recording_id):
            # The click preceded delivery of the import worker's Qt signal.
            return False
        if not self._last_failed_wav_bytes:
            self.show_overlay_error("No failed transcription to retry.")
            return False
        if (
            self._recording_start_in_progress
            or self._recording_stop_in_progress
            or self._audio_capture is not None
        ):
            # A retry paints "Processing" and takes the overlay; from the tray
            # while the microphone was open it did that over a live recording
            # (wave 15). The refusal reaches the tray, since the recording owns
            # the overlay.
            self.show_overlay_error(
                "Finish the current recording before retrying the last failed "
                "transcription."
            )
            return False
        if self._streaming_recording:
            # The microphone is closed and a streaming finalize is in flight.
            # It owns the session, and only its own result clears it
            # (`_on_transcription_ready` on the foreground road): left running
            # while the retry takes the overlay's token, its result would be
            # handled as a background one and the session would stay open for
            # good, refusing every new recording. It is another recording's
            # job, so the retry does not stop it either -- that diverted the
            # newest dictation to history only. It waits; the finalize takes
            # seconds.
            self.show_overlay_error(
                "The streaming transcript is still finalizing. Retry the last "
                "failed transcription when it has finished."
            )
            return False
        settings, detail, language_fallback_from = self._retry_settings()
        running = self._running_retry_of_the_slot(settings)
        if running is not None:
            # The same audio to the same provider twice costs money twice
            # and returns the same text twice (owner decision 2026-10-17).
            # Told, never a silent no-op: on the tray always, never through
            # `show_overlay_error`. Without a live session that paints a red
            # Error with a Retry button over the retry that is running (the
            # overlay then belongs to nobody, e.g. after a newer dictation was
            # cancelled), and the notice itself names what to do instead.
            self._logger.info(
                "retry_ignored_duplicate token=%d recording_id=%s engine=%s model=%s",
                running.token,
                running.source_recording_id or "n/a",
                running.engine,
                running.model,
            )
            self.busy_overlay_error.emit(
                "A retry of this recording is already running with the same "
                "settings; cancel it first to retry again."
            )
            return False
        # Stop what is still working on this recording, whichever job holds the
        # overlay's token -- an earlier retry that lost the token to a newer
        # dictation kept running beside its replacement, and both delivered --
        # and nothing else: a job of another recording is not this retry's to
        # stop, and the newest dictation was diverted to history only when it
        # was. A result that still arrives goes to history rather than being
        # discarded. The retry then queues like any job, behind whatever is
        # running on the single worker, and Cancel cancels it.
        for job in self._live_jobs_of_the_slot():
            self._request_job_stop(
                job.token, delivery=CONCURRENT_TRANSCRIPTION_MODE_HISTORY
            )
        self._shown_owner = object()
        self._overlay.set_state("Processing", detail)
        # The retry names the recording whose bytes it resubmits. Registered
        # from the store's slot, the job took the newest recording's id --
        # the one the stop above had just marked canceled -- and its
        # completion then deleted that recording's audio and state.
        self._submit_batch_transcription(
            self._last_failed_wav_bytes,
            settings,
            source_recording_id=self._last_failed_recording_id,
            language_fallback_from=language_fallback_from,
            is_retry=True,
            retry_reservation=reservation,
        )
        return True

    def recent_transcriptions(self, limit: int | None = None):
        max_items = (
            int(self._settings.history_max_items) if limit is None else int(limit)
        )
        return self._history_store.recent_entries(max_items)

    def transcribe_audio_file(
        self,
        file_path: str,
        settings_override: AppSettings | None = None,
        progress_callback: Callable[[str], None] | None = None,
        *,
        expected_recording_id: str | None = None,
    ) -> tuple[bool, str]:
        """Transcribe a file through the controller's serialized worker lane."""
        path = str(file_path or "").strip()
        if not path:
            return False, "No file path provided."
        if self._shutdown_started:
            return False, "The app is closing."
        with self._audio_file_in_use(path):
            ok = False
            try:
                with self._history_store.reserve_recording_audio(path):
                    ok, text = self._transcribe_audio_file_in_use(
                        path,
                        settings_override,
                        progress_callback,
                        expected_recording_id,
                    )
                return ok, text
            except (FileNotFoundError, NotADirectoryError):
                if expected_recording_id is not None:
                    return False, SELECTED_RECORDING_UNAVAILABLE
                return False, "Selected file does not exist."
            except OSError as exc:
                return False, str(exc)
            finally:
                if not ok:
                    with self._audio_files_in_use_lock:
                        self._failed_file_transcriptions += 1

    def _configured_archive_wav(self, path: Path) -> tuple[Path, str] | None:
        """Find a candidate ID. Only a byte match can resolve a recording."""
        archived = ARCHIVED_RECORDING_NAME_RE.fullmatch(path.name)
        kept = KEPT_RECORDING_NAME_RE.fullmatch(path.name)
        if archived is None and kept is None:
            return None
        profile = self._last_recording_store.state_path.parent
        try:
            resolved = path.resolve(strict=True)
            if os.path.normcase(resolved.name) != os.path.normcase(path.name):
                return None
            if kept is not None:
                # A skipped capture can live in the local fallback folder,
                # even when an archive is enabled but temporarily unavailable.
                identity = kept["rest"].partition(".")[0]
                local = default_recordings_dir(profile=profile)
                if resolved.parent == local.resolve():
                    return resolved, identity
            else:
                identity = (archived["recording_id"] or "").lower()
            archive = resolve_recordings_dir(
                self._settings.recordings_dir, existing_profile=profile
            )
            if resolved.parent != archive.resolve(strict=True):
                return None
        except OSError:
            return None
        return resolved, identity

    def _matching_archive_recovery(
        self,
        path: Path,
        recording_id: str,
        snapshot: ManagedRecordingSnapshot | None,
    ) -> tuple[UnfinishedRecording | None, bool]:
        """Return the matching WAV and whether shared identity is unsafe."""
        try:
            recordings = self._unfinished_recording_store.find_all(
                recording_id, include_suffixed=True
            )
        except OSError:
            self._logger.exception(
                "Failed to check recovery audio for an archive import"
            )
            return None, True
        for recording in recordings:
            if snapshot is not None:
                matches_audio = self._recovery_matches_snapshot(
                    recording.path, snapshot
                )
            else:
                try:
                    matches_audio = recording_files_match(path, recording.path)
                except OSError:
                    continue
            if matches_audio:
                return recording, any(
                    other.path != recording.path
                    and other.recording_id == recording.recording_id
                    for other in recordings
                )
        return None, snapshot is not None and any(
            item.recording_id == recording_id for item in recordings
        )

    def _recovery_id_conflicts(
        self,
        recording_id: str,
        recovery_path: Path | None,
        snapshot: ManagedRecordingSnapshot | None = None,
    ) -> bool:
        """Whether identifying this WAV in History by its ID could affect other audio."""
        try:
            recordings = self._unfinished_recording_store.find_all(recording_id)
        except OSError:
            self._logger.exception("Failed to check the recording's recovery identity")
            return True
        if recovery_path is not None:
            return any(item.path != recovery_path for item in recordings)
        return any(
            snapshot is None or not self._recovery_matches_snapshot(item.path, snapshot)
            for item in recordings
        )

    def _matching_archive_managed_snapshot(
        self, path: Path, recording_id: str
    ) -> ManagedRecordingSnapshot | None:
        """Match a managed or still-retryable capture by both ID and bytes."""
        if not recording_id:
            return None
        store = self._last_recording_store
        try:
            snapshot = store.snapshot_managed_recording(
                store.audio_path, expected_recording_id=recording_id
            )
            if snapshot is not None and self._recording_matches_snapshot(
                path, snapshot
            ):
                return snapshot
        except OSError:
            pass
        # A newer capture may already own the managed slot. Take immutable
        # references under the lock, then compare the WAV outside it.
        with self._audio_files_in_use_lock:
            failures = (
                (self._last_failed_wav_bytes, self._last_failed_recording_id),
                *self._older_failed_audio,
            )
        for audio, held_id in failures:
            if audio and held_id == recording_id:
                candidate = ManagedRecordingSnapshot(audio, held_id)
                if self._recovery_matches_snapshot(path, candidate):
                    return candidate
        return None

    def _recording_matches_snapshot(
        self, path: Path, snapshot: ManagedRecordingSnapshot
    ) -> bool:
        return recording_audio_matches(path, BytesIO(snapshot.audio_bytes))

    def _recovery_matches_snapshot(
        self, path: Path, snapshot: ManagedRecordingSnapshot
    ) -> bool:
        try:
            return self._recording_matches_snapshot(path, snapshot)
        except OSError:
            # A temporarily unreadable WAV cannot authorize cleanup by ID.
            return False

    def _transcribe_audio_file_in_use(
        self,
        path: str,
        settings_override: AppSettings | None,
        progress_callback: Callable[[str], None] | None,
        expected_recording_id: str | None,
    ) -> tuple[bool, str]:
        if expected_recording_id is None and not os.path.isfile(path):
            return False, "Selected file does not exist."
        managed_last_recording = self._last_recording_store.is_managed_audio_path(path)
        if expected_recording_id is not None and not managed_last_recording:
            return False, SELECTED_RECORDING_UNAVAILABLE
        managed_snapshot = None
        if managed_last_recording:
            snapshotter = getattr(
                self._last_recording_store,
                "snapshot_managed_recording",
                None,
            )
            if callable(snapshotter):
                try:
                    managed_snapshot = (
                        snapshotter(path, expected_recording_id=expected_recording_id)
                        if expected_recording_id is not None
                        else snapshotter(path)
                    )
                except OSError as exc:
                    return False, f"The last recording could not be read: {exc}"
            if managed_snapshot is None:
                if expected_recording_id is not None:
                    return False, SELECTED_RECORDING_UNAVAILABLE
                if callable(snapshotter):
                    return False, "The last recording is no longer available."
        recording_id = (
            str(getattr(managed_snapshot, "recording_id", "") or "").strip()
            if managed_snapshot is not None
            else self._current_last_recording_id()
            if managed_last_recording
            else ""
        )
        audio_source: str | bytes = (
            bytes(managed_snapshot.audio_bytes)
            if managed_snapshot is not None
            else path
        )
        conditional_transition = (
            {"expected_recording_id": recording_id}
            if managed_snapshot is not None
            else {}
        )
        created_recovery_copy: Path | None = None
        recovery_path: Path | None = None
        archive_wav: Path | None = None
        archive_snapshot: ManagedRecordingSnapshot | None = None
        recovery_conflict = False
        recovery_reservation = contextlib.ExitStack()
        identity_reservation = contextlib.ExitStack()
        resolved: _ResolvedImport | None = None
        try:
            if managed_snapshot is not None and recording_id:
                try:
                    identity_reservation.enter_context(
                        self._history_store.reserve_recovery_recording(recording_id)
                    )
                except OSError as exc:
                    return False, str(exc)
                try:
                    existing = self._unfinished_recording_store.find_all(recording_id)
                except OSError as exc:
                    return False, f"{_UNVERIFIED_MANAGED_RECOVERY} {exc}"
                if existing:
                    if len(existing) != 1 or not self._recovery_matches_snapshot(
                        existing[0].path, managed_snapshot
                    ):
                        return False, _UNVERIFIED_MANAGED_RECOVERY
                    recovery_path = existing[0].path
                elif (
                    managed_snapshot.status != "completed"
                    and isinstance(audio_source, bytes)
                    and not self._holds_no_signal(audio_source)
                ):
                    created_recovery_copy, recovery_path, recovery_conflict = (
                        self._save_managed_import_audio(managed_snapshot)
                    )
                    if recovery_path is None:
                        self.busy_overlay_error.emit(
                            "A recovery copy of the imported last recording could not be saved "
                            "(see the log). A newer dictation can replace its audio."
                        )
                if recovery_path is not None:
                    try:
                        recovery_reservation.enter_context(
                            self._history_store.reserve_recording_audio(
                                recovery_path, recovery=True
                            )
                        )
                    except OSError as exc:
                        return False, str(exc)
            elif not managed_last_recording:
                archived_recovery = None
                archive = self._configured_archive_wav(Path(path))
                if archive is not None:
                    archive_wav, archive_id = archive
                    if archive_id:
                        # Exclude Retry before reading either WAV. An archive
                        # name alone never authorizes linking or deletion.
                        try:
                            identity_reservation.enter_context(
                                self._history_store.reserve_recovery_recording(
                                    archive_id
                                )
                            )
                        except OSError as exc:
                            return False, str(exc)
                    # An overwrite after checking the slot keeps recoverable
                    # audio in the unfinished store we check next.
                    archive_snapshot = self._matching_archive_managed_snapshot(
                        archive_wav, archive_id
                    )
                    archived_recovery, recovery_conflict = (
                        self._matching_archive_recovery(
                            archive_wav, archive_id, archive_snapshot
                        )
                    )
                if archived_recovery is not None:
                    try:
                        if archived_recovery.recording_id != archive_id:
                            identity_reservation.enter_context(
                                self._history_store.reserve_recovery_recording(
                                    archived_recovery.recording_id
                                )
                            )
                        recovery_reservation.enter_context(
                            self._history_store.reserve_recording_audio(
                                archived_recovery.path, recovery=True
                            )
                        )
                    except (FileNotFoundError, NotADirectoryError):
                        # The user can still explicitly transcribe the archive
                        # if the recovery action has already finished.
                        if archive_snapshot is None:
                            recovery_reservation.close()
                    except OSError as exc:
                        return False, str(exc)
                    else:
                        recovery_path = archived_recovery.path
                # Submit the verified audio even if the selected archive changes.
                if recovery_path is not None and archived_recovery is not None:
                    recording_id = archived_recovery.recording_id
                    audio_source = str(recovery_path)
                if archive_snapshot is not None:
                    recording_id = recording_id or archive_snapshot.recording_id
                    audio_source = archive_snapshot.audio_bytes
            base_settings = settings_override or self._settings
            settings = replace(
                _settings_with_displayed_local_language(base_settings), mode="batch"
            )
            if managed_last_recording:
                self._last_recording_store.mark_transcribing(
                    engine=settings.engine,
                    model=self._selected_model_name(settings),
                    mode="import",
                    **conditional_transition,
                )
            future = self._executor.submit(
                self._transcribe_import_worker,
                audio_source,
                settings,
                progress_callback,
            )
            text, reason = self._import_result(future.result(), settings)
            if not text:
                if managed_last_recording:
                    self._last_recording_store.mark_failed(
                        reason, **conditional_transition
                    )
                return False, reason
            kept_path = "" if managed_last_recording else os.path.abspath(path)
            gap = transcript_has_gap(text)
            captured_snapshot = managed_snapshot or archive_snapshot
            snapshot_recovery_changed = (
                captured_snapshot is not None
                and recovery_path is not None
                and not self._recovery_matches_snapshot(
                    recovery_path, captured_snapshot
                )
            )
            if snapshot_recovery_changed and not gap:
                recovery_conflict = True
            if managed_last_recording and gap:
                if managed_snapshot is None:
                    kept_path = self._keep_audio_of_an_imported_last_recording(
                        audio_source, recording_id
                    )
                else:
                    if recovery_path is None or snapshot_recovery_changed:
                        created_recovery_copy, replacement, conflict = (
                            self._save_managed_import_audio(
                                managed_snapshot, verify_existing=True
                            )
                        )
                        recovery_conflict |= conflict
                        if replacement is not None and replacement != recovery_path:
                            try:
                                recovery_reservation.enter_context(
                                    self._history_store.reserve_recording_audio(
                                        replacement, recovery=True
                                    )
                                )
                            except OSError:
                                self._logger.exception(
                                    "Failed to reserve an imported recording's recovery copy"
                                )
                                replacement = None
                        recovery_path = replacement
                    if recovery_path is not None:
                        kept_path = self._copy_managed_import_audio(
                            recording_id, recovery_path
                        )
                        if not self._recovery_matches_snapshot(
                            Path(kept_path), managed_snapshot
                        ):
                            kept_path = ""
                            recovery_conflict = True
            elif gap and recovery_path is not None and not snapshot_recovery_changed:
                # A partial result must keep recoverable audio outside the
                # pruned archive.
                kept_path = os.path.abspath(recovery_path)
            elif (
                gap
                and archive_wav is not None
                and ARCHIVED_RECORDING_NAME_RE.fullmatch(archive_wav.name)
            ):
                reserved_path = recovery_path
                if archive_snapshot is not None:
                    _, recovery_path, conflict = self._save_managed_import_audio(
                        archive_snapshot, verify_existing=True
                    )
                    recovery_conflict |= conflict
                else:
                    # The archive name alone cannot verify a recovery identity.
                    recovery_path = self._keep_archive_gap_audio(archive_wav)
                try:
                    if recovery_path is not None and recovery_path != reserved_path:
                        recovery_reservation.enter_context(
                            self._history_store.reserve_recording_audio(
                                recovery_path, recovery=True
                            )
                        )
                except OSError:
                    self._logger.exception("Failed to reserve the archived audio copy")
                    recovery_path = None
                if recovery_path is None:
                    return False, unsaved_transcript_failure(
                        "The archived audio of the incomplete transcript could not "
                        "be kept outside the recording limit.",
                        text,
                    )
                kept_path = os.path.abspath(recovery_path)
            elif archive_wav is not None and (
                archive_snapshot is not None or recovery_path is not None
            ):
                # The provider transcribed verified audio, but an external
                # writer can replace the selected archive during the call.
                try:
                    linked = Path(kept_path)
                    if archive_snapshot is not None:
                        archive_matches = self._recording_matches_snapshot(
                            linked, archive_snapshot
                        )
                    elif recovery_path is not None:
                        archive_matches = recording_files_match(linked, recovery_path)
                    else:
                        archive_matches = False
                except OSError:
                    archive_matches = False
                if not archive_matches:
                    kept_path = ""
                    recovery_conflict = True
            if recording_id and not recovery_conflict:
                recovery_conflict = self._recovery_id_conflicts(
                    recording_id, recovery_path, captured_snapshot
                )
            if (
                managed_snapshot is not None
                and not self._recovery_matches_snapshot(Path(path), managed_snapshot)
                and self._current_last_recording_id() in ("", recording_id)
            ):
                # A newer capture has its own ID. Only a replacement still
                # claiming this ID could be mistaken for our transcript.
                recovery_conflict = True
            if (
                recovery_conflict
                and not gap
                and archive_wav is not None
                and archive_snapshot is None
                and recovery_path is not None
                and kept_path
            ):
                # Two names can share an ID. Link only the verified original
                # so the other file remains an independent recovery choice.
                kept_path = os.path.abspath(recovery_path)
            entry = self._append_transcript_history(
                text,
                settings,
                "import",
                # A shared ID would retire or delete the other WAV at recovery.
                source_recording_id="" if recovery_conflict else recording_id,
                source_audio_path=kept_path,
            )
            if entry is None:
                # Reported as a success, the dialog said "Saved to history"
                # for a transcript in no entry. The failure carries the text,
                # as the unfinished-recordings path does, and a managed last
                # recording is marked failed, not completed: a completion can
                # delete its audio, the only other source of the transcript.
                # A mark that fails as well (same volume as history.json)
                # must not cost the message its transcript. A managed
                # recording's `kept_path` is the gap's copy or "", never the
                # user's own file (`_drop_unlinked_audio_copy`); a copy the
                # slot cannot stand in for stays and is named in the log.
                failure = unsaved_transcript_failure(_TRANSCRIPT_NOT_SAVED_REASON, text)
                if managed_last_recording:
                    try:
                        marked = self._last_recording_store.mark_failed(
                            _TRANSCRIPT_NOT_SAVED_REASON,
                            **conditional_transition,
                        )
                    except Exception:
                        marked = False
                        self._logger.exception(
                            "Failed to persist imported recording failure state"
                        )
                    if kept_path and recovery_path is None:
                        self._drop_unlinked_audio_copy(
                            kept_path, slot_keeps_audio=bool(marked)
                        )
                    elif kept_path and kept_path != os.path.abspath(recovery_path):
                        try:
                            with self._history_store.change_recovery_audio(
                                Path(kept_path)
                            ):
                                Path(kept_path).unlink(missing_ok=True)
                        except OSError:
                            self._logger.exception(
                                "Failed to remove an unlinked recording copy"
                            )
                return False, failure
            archive_verified = (
                archive_snapshot is not None
                and bool(kept_path)
                and self._recovery_matches_snapshot(Path(kept_path), archive_snapshot)
            )
            if captured_snapshot is not None and (not gap or kept_path):
                # History owns the verified result, including when a conflict
                # prevents us from recording the shared ID on the entry.
                # A completed import retires Retry, but only a verified
                # archive link can replace a secured copy of that capture.
                release_copy = not gap and (managed_last_recording or archive_verified)
                resolved = _ResolvedImport(captured_snapshot, release_copy, archive_wav)
            if created_recovery_copy is not None and kept_path != os.path.abspath(
                created_recovery_copy
            ):
                try:
                    with self._history_store.guard_recovery_audio(
                        created_recovery_copy
                    ):
                        if (
                            recording_id not in self._secured_recordings
                            and managed_snapshot is not None
                            and self._recovery_matches_snapshot(
                                created_recovery_copy, managed_snapshot
                            )
                        ):
                            created_recovery_copy.unlink(missing_ok=True)
                except OSError:
                    self._logger.exception(
                        "Failed to remove a completed import's recovery copy"
                    )
            if managed_last_recording:
                if gap and not kept_path:
                    # No copy: the managed recording stays the kept audio,
                    # like a dictation's (`_mark_last_recording_completed`).
                    self._last_recording_store.mark_failed(
                        _GAP_KEPT_RECORDING_MESSAGE,
                        **conditional_transition,
                    )
                else:
                    if managed_snapshot is not None:
                        self._last_recording_store.mark_completed(
                            expected_recording_id=recording_id,
                            expected_audio=managed_snapshot.audio_bytes,
                        )
                    else:
                        self._last_recording_store.mark_completed()
            elif archive_verified and archive_snapshot is not None:
                # Mark even a non-conflicting slot: otherwise a later stop
                # creates a new recovery copy just as the archive rotates.
                try:
                    self._last_recording_store.mark_completed(
                        expected_recording_id=archive_snapshot.recording_id,
                        expected_audio=archive_snapshot.audio_bytes,
                    )
                except OSError:
                    self._logger.exception(
                        "Failed to release the managed copy of an archived recording"
                    )
            return True, text
        except Exception as exc:
            self._logger.exception("Failed to transcribe imported file")
            if managed_last_recording:
                try:
                    self._last_recording_store.mark_failed(
                        str(exc),
                        **conditional_transition,
                    )
                except Exception:
                    self._logger.exception(
                        "Failed to persist imported recording failure state"
                    )
            return False, str(exc)
        finally:
            try:
                recovery_reservation.close()
                if resolved is not None:
                    with self._audio_files_in_use_lock:
                        self._resolved_imports.append(resolved)
            finally:
                identity_reservation.close()
            if resolved is not None:
                self.imported_recording_saved.emit()

    def _keep_archive_gap_audio(self, path: Path) -> Path | None:
        try:
            recorded_at = datetime.fromtimestamp(path.stat().st_mtime)  # noqa: DTZ006 (local archive time)
            wav_bytes = path.read_bytes()
        except OSError:
            self._logger.exception(
                "Failed to read the archived audio of a gap transcript"
            )
            return None
        return self._write_unfinished_recording(wav_bytes, uuid4().hex, recorded_at, "")

    def _save_managed_import_audio(
        self, snapshot: ManagedRecordingSnapshot, *, verify_existing: bool = False
    ) -> tuple[Path | None, Path | None, bool]:
        """Return the new copy, the kept path, and any detected ID conflict."""
        store = self._unfinished_recording_store
        try:
            recorded_at = (
                self._recorded_at_by_recording_id.get(snapshot.recording_id)
                or datetime.now()  # noqa: DTZ005 (local wall clock, as file names)
            )
            created = store.save(
                snapshot.audio_bytes,
                recording_id=snapshot.recording_id,
                recorded_at=recorded_at,
                language_mode=snapshot.language_mode,
            )
            if created is not None:
                return created, created, False
            existing = store.find_all(snapshot.recording_id)
            if not existing:
                return None, None, False
            if len(existing) == 1 and self._recovery_matches_snapshot(
                existing[0].path, snapshot
            ):
                return None, existing[0].path, False
            if verify_existing:
                kept = store.save(
                    snapshot.audio_bytes,
                    recording_id=snapshot.recording_id,
                    recorded_at=recorded_at,
                    language_mode=snapshot.language_mode,
                    verify_existing=True,
                )
                return None, kept, True
            return None, None, True
        except Exception:
            self._logger.exception("Failed to secure an imported last recording")
            return None, None, True

    def _copy_managed_import_audio(self, recording_id: str, recovery_path: Path) -> str:
        """Link the archive copy if possible, otherwise the reserved original."""
        try:
            original = self._unfinished_recording_store.find(recording_id)
            if original is not None and original.path == recovery_path:
                return os.path.abspath(
                    self._unfinished_recording_store.copy_to(
                        original, Path(self._resolve_recordings_dir())
                    )
                )
        except OSError:
            self._logger.exception("Failed to copy the audio of an import with a gap")
        return os.path.abspath(recovery_path)

    def _keep_audio_of_an_imported_last_recording(
        self, audio_source: str | bytes, recording_id: str
    ) -> str:
        """The recordings-folder copy of the managed last recording an import
        just transcribed with a gap, "" when it could not be made. The audio is
        the import's own bytes (a snapshot of the slot), or the slot's file."""
        try:
            wav_bytes = (
                audio_source
                if isinstance(audio_source, bytes)
                else Path(audio_source).read_bytes()
            )
        except Exception:
            self._logger.exception(
                "Failed to read the last recording to keep it. recording_id=%s",
                recording_id,
            )
            return ""
        return self._keep_audio_with_transcript(
            wav_bytes,
            recording_id=recording_id,
            recorded_at=self._recorded_at_by_recording_id.get(recording_id)
            or datetime.now(),  # noqa: DTZ005 (local time on purpose, like the archive's names)
        )

    def _import_result(self, raw: str, settings: AppSettings) -> tuple[str, str]:
        # A file import must not consume recoverable audio without a History
        # entry. Explain which setting to change before trying it again.
        if not raw.strip():
            return "", _EMPTY_MODEL_TRANSCRIPT_MESSAGE
        text = self._correct_completed_batch(raw, settings).strip()
        return text, "" if text else _ALL_TEXT_REMOVED_MESSAGE

    def _transcribe_import_worker(
        self,
        audio_source: str | bytes,
        settings: AppSettings,
        progress_callback: Callable[[str], None] | None,
    ) -> str:
        """Run an import while owning the normal transcriber runtime lane."""
        runtime_lease: _TranscriberRuntimeLease | None = None
        transcriber = None
        try:
            # Isolated is allowed here for the same reason `_transcribe_worker`
            # allows it: this runs on the single shared worker, a live stream
            # holds the shared lease for its whole session, and the stream's
            # own finalize is queued onto that same worker. Waiting for the
            # shared lease here is therefore a cycle -- measured on the real
            # controller, the import blocked forever, the finalize never
            # started, and the overlay sat on "Finalizing streaming
            # transcript" with every later hotkey press refused. Nothing but
            # the Cancel hotkey or quitting recovered it.
            runtime_lease = self._acquire_transcriber_runtime(settings)
            transcriber = runtime_lease.transcriber
            if progress_callback is not None:
                self._set_transcriber_progress_callback(
                    transcriber,
                    progress_callback,
                )
            return str(transcriber.transcribe_batch(audio_source) or "")
        finally:
            try:
                if transcriber is not None:
                    self._set_transcriber_progress_callback(transcriber, None)
            except BaseException:
                self._logger.exception(
                    "Failed to clear imported-transcription progress hook"
                )
            finally:
                if runtime_lease is not None:
                    try:
                        runtime_lease.release()
                    except BaseException:
                        # Runtime cleanup must not discard a transcript that the
                        # provider already returned successfully, and must never
                        # skip the release: `_transcriber_runtime_lock` would be
                        # stranded for the process lifetime.
                        self._logger.exception(
                            "Failed to release imported-transcription runtime"
                        )

    @staticmethod
    def _set_transcriber_progress_callback(
        transcriber: object,
        callback: Callable[[str], None] | None,
    ) -> None:
        setter = getattr(transcriber, "set_progress_callback", None)
        if callable(setter):
            setter(callback)

    @staticmethod
    def _runtime_load_inside_transcription_ms(
        transcriber: object, runtime_start_ms_before: object
    ) -> int | None:
        """The model load a transcription ran first, or None if unknown.

        Only the Cohere/Granite runtime sums its start times
        (`runtime_start_ms_total`); for every other runtime the load cannot be
        told apart and stays inside ``transcribe_ms``. 0: it was loaded.
        """
        if not isinstance(runtime_start_ms_before, int):
            return None
        after = getattr(transcriber, "runtime_start_ms_total", runtime_start_ms_before)
        if not isinstance(after, int):
            return None
        return max(0, after - runtime_start_ms_before)

    @staticmethod
    def _set_transcriber_cancel_check(
        transcriber: object,
        cancel_check: Callable[[], bool] | None,
    ) -> None:
        setter = getattr(transcriber, "set_cancel_check", None)
        if callable(setter):
            setter(cancel_check)

    def cancel_current_action(self) -> None:
        if self._recording_start_in_progress:
            self._cancel_recording_start_requested = True
            return
        # Cancel active recording first.
        if self._audio_capture is not None:
            if self._streaming_recording:
                self._abort_streaming_session(
                    "Streaming canceled.",
                    beep=False,
                    finalize_stream=False,
                    preserve_audio=True,
                )
                return
            # The shared helper rather than a copy of it. This block used to
            # inline the same detach/stop/persist/archive sequence but caught a
            # failing `capture.stop()` and did nothing, while the normal stop
            # path logs it. `stop()` concatenates every recorded chunk and
            # encodes the WAV, so it raises on exactly the recording that is
            # worth the most -- a long one that no longer fits in memory -- and
            # the very next log line then reported `audio_bytes=0`, which is
            # what an instant cancel looks like.
            capture, wav_bytes = self._stop_active_capture()
            self._logger.info(
                "recording_canceled_before_transcription audio_bytes=%d",
                len(wav_bytes),
            )
            # The recording this cancel owns in the store is the one its
            # persist writes, keyed by the id handed back. A refused write
            # leaves the slot to the previous recording, which the unkeyed
            # mark relabelled canceled and the text called "this recording".
            persisted, _ = self._persist_and_archive_recording(
                capture,
                wav_bytes,
                self._open_recording_language(),
                persist_audio=bool(wav_bytes),
            )
            if persisted:
                try:
                    self._last_recording_store.mark_canceled(
                        "Recording canceled before transcription.",
                        expected_recording_id=self._last_persisted_recording_id or None,
                    )
                except Exception:
                    self._logger.exception("Failed to mark canceled recording")
            self._active_batch_settings = None
            guidance = self._retry_guidance(
                has_retry_audio=False, owns_last_recording=persisted
            )
            self._overlay.set_state("Done", f"Recording canceled. {guidance}")
            self._reset_streaming_state()
            # Canceling this recording removed the capture that was blocking any
            # deferred background inserts. Deliver every completed one now — even
            # if an unrelated transcription is still running — instead of leaving
            # them stuck as "Insert Pending" behind a transcription that can take
            # a minute (which reads as "deleted, only in history").
            self._flush_deferred_background_results(ignore_active_transcription=True)
            self._recording_released_microphone()
            return

        request_token = self._active_request_token
        if request_token is not None:
            had_job = request_token in self._jobs
            canceled_text = self._canceled_text(self._jobs.get(request_token))
            # Request a real stop; a transcript that still finishes is kept in
            # history rather than discarded.
            self._request_job_stop(
                request_token,
                delivery=CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
            )
            if self._active_request_token == request_token:
                self._active_request_token = None
                self._last_transcribe_settings = None
            if not had_job:
                self._drop_request_audio(request_token)
                # No job to carry the mark through `_request_job_stop`.
                try:
                    self._last_recording_store.mark_canceled(
                        "Transcription canceled by user."
                    )
                except Exception:
                    self._logger.exception("Failed to mark canceled transcription")
            # Clearing the active transcription may unblock deferred background
            # inserts that were waiting behind it; deliver every completed one now.
            if not self._flush_deferred_background_results(
                ignore_active_transcription=True
            ):
                self._paint_status_keeping_offer("Done", canceled_text)
            return

        # Preloading can intentionally overlap a recording or a queued batch
        # transcription. It is therefore lower priority than the user's active
        # session and is canceled only when there is no recording/job to stop.
        if self._cancel_model_preload_if_running():
            return

        # Nothing active to cancel, but the hotkey should still deliver any
        # completed results that are stuck pending insertion.
        if not self._flush_deferred_background_results(
            ignore_active_transcription=True
        ):
            self._paint_status_keeping_offer("Done", "Nothing to cancel.")

    def set_overlay_opacity_percent(self, value: int) -> None:
        clamped = max(
            OVERLAY_OPACITY_MIN_PERCENT,
            min(OVERLAY_OPACITY_MAX_PERCENT, int(value)),
        )
        if int(self._settings.overlay_opacity_percent) == clamped:
            return
        self._settings = replace(self._settings, overlay_opacity_percent=clamped)
        try:
            self._persist_overlay_setting(overlay_opacity_percent=clamped)
        except Exception as exc:
            self._logger.exception("Failed to persist overlay opacity")
            self._report_unsaved_overlay_setting("The overlay opacity", exc)

    def set_overlay_always_on_top(self, enabled: bool) -> None:
        normalized = bool(enabled)
        if bool(getattr(self._settings, "overlay_always_on_top", True)) == normalized:
            return
        self._settings = replace(self._settings, overlay_always_on_top=normalized)
        try:
            self._persist_overlay_setting(overlay_always_on_top=normalized)
        except Exception as exc:
            self._logger.exception("Failed to persist overlay always-on-top mode")
            self._report_unsaved_overlay_setting("The overlay pin mode", exc)

    def _persist_overlay_setting(self, **edits: object) -> None:
        update = getattr(self._settings_store, "update_fields", None)
        if callable(update):
            update(**edits)
        else:
            self._settings_store.save(replace(self._settings_store.load(), **edits))

    def _report_unsaved_overlay_setting(self, what: str, exc: Exception) -> None:
        """Say on the overlay that one of its own controls could not save.

        The opacity slider, the pin button and the Lang menu write straight
        to the store, and the store refuses while its file cannot be read
        (`persistence.StoreUnavailableError`). Only the log heard that
        refusal: the session kept the new value, the file kept the old one,
        and which of the two was real showed at the next start. Reported
        through the same road as the tray's own errors -- the overlay,
        keeping a pending insert offer, or the tray while a recording or a
        transcription owns the overlay (`show_overlay_error`); the in-memory
        value stays, as every other refused save keeps what the user chose.
        """
        self.show_overlay_error(f"{what} was not saved. {exc}")

    def _offered_language_modes(self) -> tuple[str, ...]:
        """The languages the active engine and model offer in the active mode.

        The model is the engine's own (`_selected_model_name`): `model_size`
        is the local model, so asking with it gave every remote model with a
        list of its own -- Deepgram nova-2, Azure MAI-Transcribe 1, Speechmatics
        Enhanced -- the engine's default, wider list.
        """
        return language_modes_for_selection(
            self._settings.engine,
            self._selected_model_name(self._settings),
            self._settings.mode,
        )

    def _sync_overlay_language_options(self) -> None:
        self._overlay.set_language_options(
            self._offered_language_modes(),
            self._settings.language_mode,
        )

    def set_language_mode(self, mode: str) -> None:
        normalized = str(mode or "").strip().lower()
        if normalized not in self._offered_language_modes():
            self._sync_overlay_language_options()
            return
        if self._settings.language_mode == normalized:
            self._sync_overlay_language_options()
            return

        self._settings = replace(self._settings, language_mode=normalized)
        try:
            self._persist_overlay_setting(language_mode=normalized)
        except Exception as exc:
            self._logger.exception("Failed to persist transcription language")
            self._report_unsaved_overlay_setting("The language selection", exc)
        self._sync_overlay_language_options()
        # No runtime teardown and no preload: the language is a per-request
        # parameter for every engine and is applied when the next job acquires
        # the runtime. Reloading here made a mistyped language selection block
        # the correction behind a full model load, and switching language for a
        # single recording evicted the model that the next dictation needs.

    def refresh_overlay_microphone_options(self) -> None:
        """Give the overlay's microphone menu today's devices and selection.

        Run on every settings load, after a device re-enumeration, and when
        the menu is about to open (`OverlayUI.microphone_menu_requested`),
        so a device plugged in since the last refresh is listed.
        The guarded device query returns immediately if a re-enumeration
        is in progress.
        """
        selected = self._warm_microphone_selected_device()
        choices = audio_devices.input_device_choices(selected)
        self._overlay.set_microphone_options(
            choices.entries, selected, choices.default_name
        )

    def set_input_device_name(self, name: str) -> None:
        """The overlay's microphone menu: persist the pick, retarget warm.

        Like `set_language_mode`, it writes the setting straight to the
        store and reports a refused save on the overlay. Refused while a
        recording owns the microphone (the overlay disables the button while
        Listening; this covers a pick from a menu left open when a hotkey
        started one): the running capture keeps its device either way, and
        the menu is put back to the setting.
        """
        normalized = str(name or "").strip()
        if (
            self._capture_owns_the_microphone()
            or normalized == self._warm_microphone_selected_device()
        ):
            self.refresh_overlay_microphone_options()
            return
        self._settings = replace(self._settings, input_device_name=normalized)
        try:
            self._persist_overlay_setting(input_device_name=normalized)
        except Exception as exc:
            self._logger.exception("Failed to persist the microphone selection")
            self._report_unsaved_overlay_setting("The microphone selection", exc)
        self.refresh_overlay_microphone_options()
        # The next cold capture reads the setting (`_build_audio_capture`);
        # a warm stream on the previous device is restarted on the new one.
        self._sync_warm_microphone_stream()

    def set_history_max_items(self, value: int) -> None:
        normalized = max(0, int(value))
        if int(self._settings.history_max_items) == normalized:
            return
        self._settings = replace(self._settings, history_max_items=normalized)

    def _cancel_model_preload_if_running(self) -> bool:
        preload = self._preload_future
        if preload is None or preload.done():
            return False

        self._preload_cancel_requested = True
        self._cancel_preload_generation(self._preload_generation, discard_staging=True)
        self._terminate_preload_download_process(force=True)
        self._paint_status_keeping_offer("Processing", "Canceling model download...")
        return True

    def _note_preload_cleanup(self, generation: int, left_files: int) -> None:
        """Record that a canceled preload left partials it could not remove.

        The Local tab's drain says so; this road ignored the same count and
        painted "Model preload canceled." over gigabytes a scanner still
        held. Keyed by generation so a retired worker's note cannot describe
        the current preload's cancel.
        """
        plural = "" if left_files == 1 else "s"
        with self._preload_result_lock:
            self._preload_cleanup_notes[generation] = (
                f" {left_files} incomplete file{plural} could not be removed: "
                "still in use."
            )

    def _set_preload_download_process(
        self,
        process: subprocess.Popen | None,
        model_dir: str = "",
        model_name: str | None = None,
    ) -> None:
        with self._preload_download_lock:
            self._preload_download_process = process
            if process is None:
                self._preload_downloading_model = None
                self._preload_downloading_dir = ""
            else:
                self._preload_downloading_model = (
                    model_name or self._preload_target_model
                )
                self._preload_downloading_dir = str(model_dir or "")

    def preload_downloading_model(self) -> tuple[str, str] | None:
        """Model and target directory the preload is downloading, if any.

        The settings dialog runs its own download queue and knows nothing about
        this one. Selecting a missing model and saving starts a download here,
        which then ran invisibly: the Local tab still listed the model as "Not
        downloaded" while bytes were arriving, and a second download started
        from that tab competed with it for the same link. The directory is part
        of the answer because the dialog can be pointed at a different Model Dir
        than the one this download is filling.
        """
        with self._preload_download_lock:
            name = self._preload_downloading_model
            if not name:
                return None
            return name, self._preload_downloading_dir

    def _terminate_preload_download_process(self, *, force: bool = False) -> None:
        """Kill the preload's download process.

        ``force`` is for the user's cancel and for a download ending itself;
        every other caller leaves the successor's still-wanted download alone.
        """
        with self._preload_download_lock:
            if (
                not force
                and self._preload_download_process is not None
                and self._retirement_download_wanted()
                and (
                    self._preload_downloading_model,
                    self._preload_downloading_dir,
                )
                == self._retirement_download
            ):
                # The successor's download, still wanted: a preload restart, a
                # finished preload or a Settings save does not end it. Its own
                # loop ends it when the selection changes or the app quits.
                return
            process = self._preload_download_process
            self._preload_download_process = None
            self._preload_downloading_model = None
            self._preload_downloading_dir = ""

        if process is None:
            return
        terminate_model_download_process(process)
        # Release the canceled child's reader and log without waiting on I/O.
        release_model_download_process(process)

    def _download_model_for_preload(
        self,
        settings: AppSettings,
        generation: int | None = None,
        *,
        retirement: bool = False,
    ) -> None:
        """Fetch the selected local model through the one download slot.

        ``retirement``: the start's download of a retired model's successor. It
        is not tied to a preload generation (`_retirement_download_wanted` ends
        it), so the preload restarts an unrelated save causes do not.
        """
        from .transcriber.local_faster_whisper import find_cached_models

        use_legacy_cancel_flag = generation is None and not retirement
        generation = self._preload_generation if generation is None else generation

        def _canceled() -> bool:
            if self._shutdown_started or download_shutdown_requested():
                return True
            if retirement:
                return not self._retirement_download_wanted()
            return self._preload_generation_was_canceled(generation) or (
                use_legacy_cancel_flag and self._preload_cancel_requested
            )

        if _canceled():
            raise ModelDownloadCanceled("Model download canceled.")
        # Before any download: on Windows ARM64 (no CTranslate2) the preload
        # fetched a whole Whisper model only to fail loading it afterwards.
        reason = local_runtime_support.unavailable_reason(settings.model_size)
        if reason:
            raise RuntimeError(reason)
        if getattr(settings, "offline_mode", False):
            return

        model_name = settings.model_size
        model_dir = getattr(settings, "model_dir", "")
        cached = find_cached_models(model_dir)
        if model_name in cached:
            return

        # Every download in the process goes through one coordinator. Without
        # it this path and the Local tab each spawned a worker against the same
        # cache directory: the second one then measured a directory the first
        # owned and sat at 0% forever.
        coordinator = model_download_coordinator()
        try:
            outcome = coordinator.acquire(
                model_name,
                model_dir,
                explicit=False,
                cancel_check=_canceled,
            )
        except ModelDownloadCanceled as exc:
            raise ModelDownloadCanceled("Model download canceled.") from exc
        if outcome == ACQUIRE_JOINED:
            # The Local tab (or an earlier preload) just finished this exact
            # model while we waited; nothing left to fetch.
            return

        succeeded = False
        try:
            try:
                process = start_model_download_process(model_name, model_dir)
            except Exception as exc:
                raise RuntimeError(f"Failed to start model download: {exc}") from exc

            self._set_preload_download_process(process, model_dir, model_name)
            try:
                while True:
                    if _canceled():
                        self._terminate_preload_download_process(force=True)
                        # Keep the partial bytes when the user explicitly asked
                        # for this model in the Local tab: that request is
                        # waiting to resume from them, and wiping them made a
                        # multi-gigabyte download restart from zero.
                        if (
                            not self._shutdown_started
                            and not download_shutdown_requested()
                            and not coordinator.has_explicit_interest(
                                model_name, model_dir
                            )
                        ):
                            from .transcriber.local_faster_whisper import (
                                cleanup_incomplete_model_download,
                            )

                            # A settings change ends the old preload, but its
                            # finished Hub files can still be reused later.
                            with self._preload_result_lock:
                                discard_staging = not retirement and (
                                    generation
                                    in self._preload_discard_staging_generations
                                    or (
                                        use_legacy_cancel_flag
                                        and self._preload_cancel_requested
                                    )
                                )
                            left = cleanup_incomplete_model_download(
                                model_name, model_dir, discard_staging=discard_staging
                            ).left_files
                            if left:
                                self._note_preload_cleanup(generation, left)
                        raise ModelDownloadCanceled("Model download canceled.")
                    returncode = process.poll()
                    if returncode is not None:
                        if returncode != 0:
                            detail = model_download_process_error(process)
                            raise ModelDownloadError(
                                detail or f"Model download failed for '{model_name}'."
                            )
                        model_download_process_error(process)
                        succeeded = True
                        return
                    time.sleep(0.2)
            finally:
                self._set_preload_download_process(None)
        finally:
            coordinator.release(model_name, model_dir, succeeded=succeeded)

    def _register_hotkey_with_fallback(self) -> bool:
        """Register the recording hotkey, falling back if it is already taken.

        The user's chosen hotkey is never overwritten in settings. Another
        process holding it (a terminal, an IDE) is a temporary condition, and
        persisting the fallback used to make it permanent: once the other app
        closed, the app had already forgotten what the user actually wanted.
        The preference stays, the fallback is a runtime-only substitution, and
        `_reclaim_preferred_hotkey` keeps trying to take the real one back.
        """
        preferred = self._settings.hotkey
        try:
            self._hotkey_manager.register(preferred)
            self._hotkey_notice = None
            self._active_hotkey = preferred
            self._stop_hotkey_reclaim()
            return True
        except (HotkeyRegistrationError, ValueError) as exc:
            self._logger.warning("Preferred hotkey %s unavailable: %s", preferred, exc)

        # Never take a combination the user has assigned to one of this
        # app's own optional hotkeys. `_register_hotkey_with_fallback` runs
        # first, so a fallback that collided would make the cancel, overlay
        # or re-paste registration fail afterwards with "in use by another
        # program" -- the other program being this one.
        # Compare the parsed (modifiers, key) pair, not the typed string.
        # "Ctrl+Win+F9", "Win+Ctrl+F9", "Control+Win+F9" and "Ctrl + Win + F9"
        # are the same hotkey to Windows but four different strings, so a
        # hand-edited settings.json walked straight past a text comparison.
        reserved = set()
        for combo in (
            getattr(self._settings, "cancel_hotkey", ""),
            getattr(self._settings, "show_overlay_hotkey", ""),
            getattr(self._settings, "repaste_hotkey", ""),
        ):
            if not combo or not combo.strip():
                continue
            try:
                reserved.add(parse_hotkey(combo))
            except (ValueError, TypeError):
                # An unparsable stored hotkey cannot be registered either,
                # so it cannot collide with anything.
                continue
        for fallback in FALLBACK_HOTKEYS:
            if fallback == preferred:
                continue
            try:
                fallback_key = parse_hotkey(fallback)
            except (ValueError, TypeError):
                self._logger.error(
                    "Fallback hotkey %s is not a valid combination.", fallback
                )
                continue
            if fallback_key in reserved:
                self._logger.info(
                    "Skipping fallback hotkey %s: it is assigned to another "
                    "action in this app.",
                    fallback,
                )
                continue
            try:
                self._hotkey_manager.register(fallback)
            except (HotkeyRegistrationError, ValueError) as exc:
                self._logger.warning(
                    "Fallback hotkey %s unavailable: %s", fallback, exc
                )
                continue
            self._active_hotkey = fallback
            self._hotkey_notice = (
                f"'{preferred}' is used by another program; taken back "
                "automatically once it is free."
            )
            self._start_hotkey_reclaim()
            return True

        self._active_hotkey = ""
        self._hotkey_notice = (
            f"'{preferred}' and every fallback are in use by other programs. "
            "Pick a different hotkey in Settings."
        )
        self._start_hotkey_reclaim()
        return False

    def _start_hotkey_reclaim(self) -> None:
        timer = getattr(self, "_hotkey_reclaim_timer", None)
        if timer is not None and not timer.isActive():
            timer.start()

    def _stop_hotkey_reclaim(self) -> None:
        timer = getattr(self, "_hotkey_reclaim_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()

    @QtCore.Slot()
    def _reclaim_preferred_hotkey(self) -> None:
        """Take the preferred hotkey back once the other program releases it."""
        if self._shutdown_started:
            self._stop_hotkey_reclaim()
            return
        preferred = self._settings.hotkey
        if self._active_hotkey == preferred:
            self._stop_hotkey_reclaim()
            return
        if not self._active_hotkey:
            # Nothing is registered at all: the preferred key and every
            # fallback were busy at startup. Retrying only the preferred one
            # means the app never notices when a *fallback* frees up, and
            # the user stays with no hotkey until they open Settings and
            # save. Re-run the whole chain instead.
            if self._transcription_runtime_active():
                return
            if self._register_hotkey_with_fallback():
                self._hotkey_registration_ok = True
                self.show_idle_status()
            return
        # Never swap the binding out from under a running dictation.
        if self._transcription_runtime_active():
            return
        # `HotkeyManager.register` unregisters the current binding *before*
        # trying the new one and does not put it back on failure. Attempting a
        # reclaim that fails therefore destroys the working fallback and leaves
        # the user with no hotkey at all — worse than the problem this timer
        # exists to solve, and invisible, because the idle line would still
        # advertise the fallback.
        previously_active = self._active_hotkey
        try:
            self._hotkey_manager.register(preferred)
        except (HotkeyRegistrationError, ValueError):
            self._restore_hotkey_after_failed_reclaim(previously_active)
            return
        self._active_hotkey = preferred
        self._hotkey_notice = None
        # A total registration failure earlier left this False, and
        # `show_idle_status` short-circuits to the Error state while it is —
        # so a successful reclaim would fix the hotkey but pin the overlay to
        # "Hotkey registration failed" until the user saved Settings.
        self._hotkey_registration_ok = True
        self._stop_hotkey_reclaim()
        self._logger.info("Reclaimed the preferred hotkey %s", preferred)
        self.show_idle_status()

    def _restore_hotkey_after_failed_reclaim(self, previously_active: str) -> None:
        """Put the fallback back after a failed attempt to reclaim the preferred key."""
        if not previously_active:
            return
        try:
            self._hotkey_manager.register(previously_active)
        except (HotkeyRegistrationError, ValueError):
            self._logger.error(
                "Reclaiming %r failed and the fallback %r could not be restored; "
                "no recording hotkey is registered.",
                self._settings.hotkey,
                previously_active,
            )
            self._active_hotkey = ""
            self._hotkey_registration_ok = False
            self._hotkey_notice = (
                f"'{previously_active}' was lost while trying to take "
                f"'{self._settings.hotkey}' back, and neither could be "
                "registered. Pick a different hotkey in Settings."
            )
            self.show_idle_status()
            return
        self._logger.debug(
            "Preferred hotkey %r still in use; kept the fallback %r.",
            self._settings.hotkey,
            previously_active,
        )

    def _register_cancel_hotkey(self) -> bool:
        manager = self._cancel_hotkey_manager
        if manager is None:
            self._cancel_hotkey_notice = None
            return True

        cancel_hotkey = (self._settings.cancel_hotkey or "").strip()
        if not cancel_hotkey:
            self._cancel_hotkey_notice = None
            try:
                manager.unregister()
                return True
            except HotkeyRegistrationError:
                self._logger.exception("Failed to unregister disabled cancel hotkey")
                self._cancel_hotkey_notice = (
                    "The disabled cancel hotkey could not be unregistered. "
                    "Restart the app before reusing that key combination."
                )
                return False

        try:
            manager.register(cancel_hotkey)
            self._cancel_hotkey_notice = None
            return True
        except (HotkeyRegistrationError, ValueError):
            self._logger.exception(
                "Failed to register cancel hotkey: %s", cancel_hotkey
            )
            self._cancel_hotkey_notice = (
                f"Cancel hotkey registration failed ({cancel_hotkey}). "
                f"Use another key combo (default: {DEFAULT_CANCEL_HOTKEY})."
            )
            return False

    def _register_repaste_hotkey(self) -> bool:
        manager = self._repaste_hotkey_manager
        if manager is None:
            self._repaste_hotkey_notice = None
            return True

        repaste_hotkey = (
            str(getattr(self._settings, "repaste_hotkey", "") or "")
        ).strip()
        if not repaste_hotkey:
            self._repaste_hotkey_notice = None
            try:
                manager.unregister()
                return True
            except HotkeyRegistrationError:
                self._logger.exception("Failed to unregister disabled re-paste hotkey")
                self._repaste_hotkey_notice = (
                    "The disabled re-paste hotkey could not be unregistered. "
                    "Restart the app before reusing that key combination."
                )
                return False

        try:
            manager.register(repaste_hotkey)
            self._repaste_hotkey_notice = None
            return True
        except (HotkeyRegistrationError, ValueError):
            self._logger.exception(
                "Failed to register re-paste hotkey: %s", repaste_hotkey
            )
            self._repaste_hotkey_notice = (
                f"Re-paste hotkey registration failed ({repaste_hotkey}). "
                "Use another key combo or clear it in Settings."
            )
            return False

    def _register_show_overlay_hotkey(self) -> bool:
        manager = self._show_overlay_hotkey_manager
        if manager is None:
            self._show_overlay_hotkey_notice = None
            return True

        show_overlay_hotkey = (self._settings.show_overlay_hotkey or "").strip()
        if not show_overlay_hotkey:
            self._show_overlay_hotkey_notice = None
            try:
                manager.unregister()
                return True
            except HotkeyRegistrationError:
                self._logger.exception(
                    "Failed to unregister disabled show-overlay hotkey"
                )
                self._show_overlay_hotkey_notice = (
                    "The disabled show-overlay hotkey could not be unregistered. "
                    "Restart the app before reusing that key combination."
                )
                return False

        try:
            manager.register(show_overlay_hotkey)
            self._show_overlay_hotkey_notice = None
            return True
        except (HotkeyRegistrationError, ValueError):
            self._logger.exception(
                "Failed to register show-overlay hotkey: %s", show_overlay_hotkey
            )
            self._show_overlay_hotkey_notice = (
                f"Show-overlay hotkey registration failed ({show_overlay_hotkey}). "
                "Use another key combo or clear it in Settings."
            )
            return False

    def _release_all_global_hotkeys(self) -> None:
        """Give every combination this app holds back to Windows.

        `HotkeyManager.register` unregisters only its *own* id, and Windows
        refuses a combination another id already holds -- including one of
        ours. Registering the four in id order therefore fails for any change
        that moves a combination from a later id onto an earlier one: the
        show-overlay hotkey taking over the re-paste hotkey's combination, or
        the two being swapped. Save-time validation does not see it, because
        the *saved* set has no conflict; the collision exists only during the
        re-registration. Measured against the real `RegisterHotKey` with both
        ids on one thread: error 1409, the show-overlay hotkey left
        unregistered, and the combination it wanted free the moment the later
        id gave it up. Only the recording hotkey recovers by itself, through
        the reclaim timer -- the other three stay dead until the app restarts.

        A manager whose `unregister` fails keeps holding its combination and
        stays marked registered, which is the pre-existing behaviour: whichever
        registration then collides reports it through its own notice. Keep
        releasing the rest regardless.

        The recording entry is inert for the registration pass -- `register`
        unregisters its own id first and nothing registers before id 1, so
        removing it survives every collision test. `shutdown` shares this
        helper and does need it, which is what pins it.
        """
        managers = (
            ("recording", self._hotkey_manager),
            ("cancel", self._cancel_hotkey_manager),
            ("show-overlay", self._show_overlay_hotkey_manager),
            ("re-paste", self._repaste_hotkey_manager),
        )
        for label, manager in managers:
            if manager is None:
                continue
            try:
                manager.unregister()
            except Exception:
                self._logger.exception("Failed to unregister %s hotkey", label)

    def _register_all_global_hotkeys(self) -> bool:
        """Release every combination we hold, then claim the configured four."""
        self._release_all_global_hotkeys()
        self._hotkey_registration_ok = self._register_hotkey_with_fallback()
        self._cancel_hotkey_registration_ok = self._register_cancel_hotkey()
        self._show_overlay_hotkey_registration_ok = self._register_show_overlay_hotkey()
        self._repaste_hotkey_registration_ok = self._register_repaste_hotkey()
        # The badge names the re-paste hotkey only while it is registered:
        # a save, the startup and every resume land here.
        self._update_not_inserted_badge()
        return (
            self._hotkey_registration_ok
            and self._cancel_hotkey_registration_ok
            and self._show_overlay_hotkey_registration_ok
            and self._repaste_hotkey_registration_ok
        )

    def _hotkey_registration_state(self) -> tuple:
        """Everything the idle line prints about the four registrations."""
        return (
            self._active_hotkey,
            self._hotkey_registration_ok,
            self._hotkey_notice,
            self._cancel_hotkey_registration_ok,
            self._cancel_hotkey_notice,
            self._show_overlay_hotkey_registration_ok,
            self._show_overlay_hotkey_notice,
            self._repaste_hotkey_registration_ok,
            self._repaste_hotkey_notice,
        )

    def refresh_hotkey_registration(self) -> None:
        """Re-register global hotkeys after Windows resumes or opens Explorer.

        Repainted only when the registration state changed. Every other
        writer of that state repaints the idle line (`reload_settings`, the
        reclaim timer, a failed reclaim); this one did not, so a resume that
        substituted a fallback -- or lost every combination -- left the
        overlay advertising a key that no longer fired, and one that repaired
        an earlier failure left it on Error until the next save. But an
        *unconditional* repaint was the wrong fix: this runs after every wake
        from sleep -- with `restore_visibility` right behind it -- and 500 ms
        after the two "open recordings folder" buttons, and it painted "Idle"
        over a finished Done transcript and over the Error whose Insert
        button is the only way to recover a failed streaming tail. A resume
        that changed nothing now paints nothing, as before; one that did
        repaints through `show_idle_status`, which keeps a pending Insert
        offer in the line it paints.
        """
        before = self._hotkey_registration_state()
        if not self._register_all_global_hotkeys():
            self._logger.warning("Global hotkey refresh did not fully succeed.")
        if self._hotkey_registration_state() != before:
            self.show_idle_status()
