from __future__ import annotations

import re
from typing import NamedTuple

from . import __version__

# Global configuration values. Keep defaults and tunables centralized here.

APP_NAME = "stt_app"
# The name every HTTP request of the app carries. urllib's own
# `Python-urllib/3.x` is refused by Groq's edge with HTTP 403 (Cloudflare
# error 1010, measured 2026-12-08), which read as a refused API key.
APP_USER_AGENT = f"{APP_NAME}/{__version__}"
LEGACY_APP_NAME = "tts_app"
APP_DISPLAY_NAME = "Voice Dictation App"
APP_LOGGER_NAME = "stt_app"
# Explicit Windows AppUserModelID. Without one, Windows groups our windows
# under the host process (python.exe / pythonw.exe) and shows its generic icon
# on the taskbar (e.g. for the Settings dialog). Setting an explicit, stable ID
# makes the taskbar button use the app/window icon instead.
APP_USER_MODEL_ID = "Farfeleder.VoiceDictationApp"
# How long a quit may take before the process is ended anyway, with every
# thread's stack written to the log. A normal quit takes about 0.4 s with a
# loaded WebGPU runtime (measured 2026-10-03), and the slowest bounded step,
# killing a Node runtime that ignores its shutdown command, about 4 s.
QUIT_WATCHDOG_TIMEOUT_S = 15.0
# A wake from sleep closes a kept Cohere/Granite runtime (its GPU device does
# not survive the suspend) and loads it again in the background: the first
# attempt waits a moment, because the GPU driver may not be back yet, and a
# failed one is retried after a longer pause, at most this many times in all.
# Past that the model loads at the next dictation, as it did before.
RESUME_PRELOAD_DELAY_MS = 3_000
RESUME_PRELOAD_RETRY_DELAY_MS = 10_000
RESUME_PRELOAD_MAX_ATTEMPTS = 3

SCHEMA_VERSION = 25

# Hotkeys: RegisterHotKey requires at least one non-modifier key.
# Original default that worked reliably in this project.
DEFAULT_HOTKEY = "Ctrl+Alt+Space"
# Tried in order when the preferred hotkey is already owned by another process.
# Every entry must end in a NON-modifier key: RegisterHotKey matches the
# modifier state exactly, so a combination whose key is itself a modifier (the
# old "Ctrl+Win+LShift") registers successfully and can then never fire.
# Ctrl+Win+Space is deliberately absent — Windows owns it for input-language
# switching.
#
# RegisterHotKey takes a combination *globally*: the foreground app never
# sees it again. An automatic fallback the user never chose must therefore
# not be something another program needs. Ruled out for that reason:
#   Ctrl+Shift+Space  parameter hints in VS Code / Visual Studio,
#                     smart-complete in the JetBrains IDEs
#   Ctrl+Alt+D        a bound command in Visual Studio
#   Ctrl+Alt+F8       "Quick Evaluate Expression" in the JetBrains IDEs
#   Ctrl+Alt+F9       "Calculate all worksheets in all open workbooks" in
#                     Microsoft Excel. In-app rather than a global grab --
#                     which is exactly why taking it globally is worse: Excel
#                     would never receive the key again on that machine.
#   Ctrl+Alt+F1/F6/F8/F11/F12  the legacy Intel Graphics Control Panel could
#                     register these system-wide, when it is installed and
#                     its hotkeys are enabled -- often neither is true, and
#                     the newer Command Center dropped the feature. Note
#                     DEFAULT_CANCEL_HOTKEY and DEFAULT_SHOW_OVERLAY_HOTKEY
#                     are in that range: they are user-visible defaults the
#                     user can change and sees fail loudly, which is a very
#                     different thing from a silent automatic substitution.
#   Ctrl+Win+Space    Windows owns it for input-language switching
# That rules out the whole Ctrl+Alt+F-key row. Ctrl+Win with a function key
# is the space that is actually free: editors bind Ctrl+Alt and Ctrl+Shift
# heavily and the Win modifier hardly at all, Windows itself uses only
# Win+Ctrl+F4 (close virtual desktop), and a survey of PowerToys, Windows
# Terminal, Teams, Zoom, Discord, the GPU vendor tools and the major
# peripheral suites found no default on Win+Ctrl+F6..F9. All four were also
# verified free on a normal desktop.
#
# F10/F11/F12 are left out as a precaution only: the app's own defaults sit
# on Ctrl+Alt+F11 and Ctrl+Alt+F12, and keeping the recording fallback out
# of that number range avoids confusing a user who reads both lists. It is
# not a technical collision -- Ctrl+Win+F11 and Ctrl+Alt+F11 are different
# hotkeys, and all of Ctrl+Win+F10/F11/F12 measured free. The real guard is
# in `_register_hotkey_with_fallback`, which skips any fallback equal to the
# user's configured cancel, overlay or re-paste hotkey.
FALLBACK_HOTKEYS = (
    "Ctrl+Win+F9",
    "Ctrl+Win+F8",
    "Ctrl+Win+F7",
    "Ctrl+Win+F6",
)
FALLBACK_HOTKEY = FALLBACK_HOTKEYS[0]
# How often to try to reclaim the preferred hotkey while running on a fallback.
# The usual cause is another app that grabbed it first (a terminal, an IDE);
# when that app closes the preferred combination should come back on its own.
HOTKEY_RECLAIM_INTERVAL_MS = 30_000
DEFAULT_HOTKEY_ID = 1
DEFAULT_CANCEL_HOTKEY = "Ctrl+Alt+F12"
DEFAULT_CANCEL_HOTKEY_ID = 2
# Hotkey that only brings the overlay to the front (same action as the tray's
# "Show overlay"). Preset for an out-of-the-box experience but optional:
# clearing the field stores an empty string, which disables the hotkey.
DEFAULT_SHOW_OVERLAY_HOTKEY = "Ctrl+Alt+F11"
DEFAULT_SHOW_OVERLAY_HOTKEY_ID = 3
# Optional hotkey that pastes the last transcript again into the currently
# focused window. Empty string = disabled; no default combo is preset because
# an accidental global paste shortcut is riskier than an overlay reveal.
DEFAULT_REPASTE_HOTKEY = ""
DEFAULT_REPASTE_HOTKEY_ID = 4

# NVIDIA NeMo models served by the pure-Python `onnx-asr` runtime; the rest of
# their wiring is further down. Declared here because the default names one.
PARAKEET_MODEL_SIZE = "parakeet-tdt-0.6b-v3"
# FluidVoice Labs' Fluid Speech Pro: Parakeet TDT 0.6B v3 post-trained (CC-BY-4.0),
# loaded from the vendor's own ONNX repository by the same onnx-asr runtime. See
# `docs/models.md` for its licence and the measurements.
FLUID_SPEECH_PRO_MODEL_SIZE = "fluid-speech-pro"
# Every Parakeet-family TDT model: they share the language handling (Auto only,
# no `language=` sent).
PARAKEET_MODEL_SIZES = (PARAKEET_MODEL_SIZE, FLUID_SPEECH_PRO_MODEL_SIZE)

# IBM Granite Speech 5.0 470M TurboCTC, multilingual revision. Declared here
# because the default names it; the rest of its wiring is further down.
GRANITE_CTC_MODEL_SIZE = "granite-5.0-470m-turboctc-multi"

# What a fresh install transcribes with: the multilingual TurboCTC, not
# Parakeet v3 (the default from 2026-08-27 to 2026-11-26) and not faster-whisper
# `small`. Measured on 25 German and 25 English FLEURS clips (2026-11-25, about
# 500 words per language, so differences under 1 point are noise): German 4.27 %
# and English 4.14 % WER against Parakeet v3's 6.50 % and 4.89 %, real-time
# factor 0.023 against 0.085, and a 552 MB download against 670 MB. It needs
# neither a GPU nor Node.js and detects its language itself.
#
# What it costs: seven languages (English, French, German, Spanish, Portuguese,
# Italian, Japanese) where Parakeet v3 covers 25 European ones, so the model
# note on the Transcription tab and the picker label say so, and a user whose
# language is not among the seven picks Parakeet there. It is batch-only like
# Parakeet, and `DEFAULT_MODE` is `batch`, so the out-of-the-box combination is
# consistent -- picking streaming in Settings names the model in the disabled
# entry's tooltip.
# Changing this does not touch an existing install: `SettingsStore.load` only
# falls back to the default when the key is absent.
DEFAULT_MODEL_SIZE = GRANITE_CTC_MODEL_SIZE
# What `LocalFasterWhisperTranscriber` loads when its caller names no model.
# Separate from `DEFAULT_MODEL_SIZE` since that one is no longer a
# faster-whisper size, and passing it would build a model that cannot load.
# Also the benchmark CLI's fallback. `small` until it was retired (2026-12-07).
DEFAULT_FASTER_WHISPER_MODEL_SIZE = "large-v3-turbo"
DEFAULT_LANGUAGE_MODE = "auto"
DEFAULT_ENGINE = "local"
DEFAULT_MODE = "batch"
# What happens to an in-flight transcription when a new recording starts while it
# is still running. A finished transcription is never discarded:
#   "insert"  -> keep running; insert its result into the window that was focused
#               when it was recorded, and save it to history (default).
#   "history" -> keep running; save its result to history only (do not insert).
#   "cancel"  -> request a real stop (local compute is aborted, a not-yet-started
#               remote upload never starts); if it still finishes, save to history.
CONCURRENT_TRANSCRIPTION_MODE_INSERT = "insert"
CONCURRENT_TRANSCRIPTION_MODE_HISTORY = "history"
CONCURRENT_TRANSCRIPTION_MODE_CANCEL = "cancel"
VALID_CONCURRENT_TRANSCRIPTION_MODES = (
    CONCURRENT_TRANSCRIPTION_MODE_INSERT,
    CONCURRENT_TRANSCRIPTION_MODE_HISTORY,
    CONCURRENT_TRANSCRIPTION_MODE_CANCEL,
)
DEFAULT_CONCURRENT_TRANSCRIPTION_MODE = CONCURRENT_TRANSCRIPTION_MODE_INSERT
# When True, a finished queued transcription is inserted into its captured
# window as soon as it completes, even while another transcription is still
# running. An active recording (or an in-progress start/stop) always blocks
# insertion. When False, queued results are inserted only once no
# transcription is running (the pre-existing behavior).
DEFAULT_IMMEDIATE_BACKGROUND_INSERT = False
# Where a finished transcript is inserted:
#   "recording_window" -> the window/control that was focused when its
#                         recording started (default; a queued result follows
#                         its own recording even after the user moved on).
#   "current_window"   -> whatever window/control is focused at the moment the
#                         transcript is ready to insert.
# The caret position inside the target control is always the position at
# insert time; Windows offers no way to paste at a remembered caret offset.
INSERT_TARGET_RECORDING_WINDOW = "recording_window"
INSERT_TARGET_CURRENT_WINDOW = "current_window"
VALID_INSERT_TARGETS = (
    INSERT_TARGET_RECORDING_WINDOW,
    INSERT_TARGET_CURRENT_WINDOW,
)
DEFAULT_INSERT_TARGET = INSERT_TARGET_RECORDING_WINDOW
DEFAULT_VAD_ENABLED = False
DEFAULT_MODEL_SPEECH_DETECTION_ENABLED = False
# Keep one PortAudio input stream open so a recording starts instantly even on
# machines where opening the microphone takes seconds (EDR/GPO-hooked audio
# stacks). Opt-in because the microphone then stays open all the time and
# Windows shows the microphone-in-use indicator permanently.
DEFAULT_KEEP_MICROPHONE_WARM = False
DEFAULT_SAVE_LAST_WAV = False
DEFAULT_SAVE_ALL_RECORDINGS = False
DEFAULT_RECORDINGS_DIR = ""
DEFAULT_RECORDINGS_MAX_COUNT = 10
# 0 turns pruning off entirely: every archived recording is kept.
RECORDINGS_MAX_COUNT_UNLIMITED = 0
# Upper bound of the retention spin box; past this "keep unlimited" is the
# honest setting rather than a number nobody counts to.
RECORDINGS_MAX_COUNT_CEILING = 100_000
DEFAULT_HISTORY_MAX_ITEMS = 500
HISTORY_MAX_ITEMS_MAX = 5_000
DISPLAY_TIMEZONE_LOCAL = "local"
DISPLAY_TIMEZONE_UTC = "utc"
VALID_DISPLAY_TIMEZONES = (DISPLAY_TIMEZONE_LOCAL, DISPLAY_TIMEZONE_UTC)
DEFAULT_DISPLAY_TIMEZONE = DISPLAY_TIMEZONE_LOCAL
DEFAULT_PASTE_MODE = "auto"
DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD = False
DEFAULT_ALLOW_INSECURE_KEY_STORAGE = False
DEFAULT_OFFLINE_MODE = False
# What the `offline_mode` setting is called on screen. A message that points
# the user at it quotes this name, so a rename is made here once.
NEVER_DOWNLOAD_LABEL = "Never download models"
# The Models tab's folder setting, named by messages and scripts.
MODEL_FOLDER_LABEL = "Model Folder"
# On by default: the setting only takes effect once a Cohere/Granite model is
# selected, and a user who selects one wants to dictate with it. Without it
# every single dictation pays the full Node + ONNX model load, while
# faster-whisper and Nemotron stay warm. Users who need the RAM/VRAM back can
# turn it off; existing settings files keep whatever they stored.
DEFAULT_KEEP_ONNX_MODEL_LOADED = True
# Execution-device policy for the local ONNX engines. "auto" keeps the existing
# behaviour (GPU first, CPU fallback); the rest let the user pin a device when
# a benchmark shows one is better on their hardware. The per-model CPU
# preference this used to mention went away with Granite 4.1 Plus/NAR, the only
# two models that needed it.
DEFAULT_LOCAL_ONNX_DEVICE = "auto"
DEFAULT_START_BEEP_ENABLED = False
DEFAULT_START_BEEP_TONE = "soft"
# Completion tone after a successful transcript insertion (batch, queued
# background, and re-paste inserts; streaming appends stay silent). Shares the
# start-tone choices; a different default tone keeps start/end distinguishable.
DEFAULT_COMPLETION_BEEP_ENABLED = False
DEFAULT_COMPLETION_BEEP_TONE = "chime"
# Middle-clicking the tray icon toggles dictation (same as the hotkey).
DEFAULT_TRAY_MIDDLE_CLICK_TOGGLE = True
DEFAULT_OVERLAY_ALWAYS_ON_TOP = True
VALID_START_BEEP_TONES = ("soft", "high", "chime", "system")
# User-defined technical terms/names to bias transcription toward. Applies to
# local faster-whisper, OpenAI, Groq, AssemblyAI, and Deepgram; see
# parse_custom_vocabulary() for the raw-text parsing rules.
DEFAULT_CUSTOM_VOCABULARY = ""
CUSTOM_VOCABULARY_MAX_TERMS = 100

# --- Model directory configuration ---
# How faster-whisper resolves models (WhisperModel constructor):
#
#   1. If model_size_or_path is an EXISTING DIRECTORY on disk:
#      -> Uses it directly as the model (must contain: config.json, model.bin,
#         tokenizer.json, and vocabulary.txt or vocabulary.json).
#
#   2. Otherwise, maps the short name (e.g. "large-v3") to a HuggingFace repo ID
#      (e.g. "Systran/faster-whisper-large-v3") and calls
#      huggingface_hub.snapshot_download(repo_id, cache_dir=download_root).
#      The default cache directory is:
#        Windows: %USERPROFILE%\.cache\huggingface\hub\
#        Linux:   ~/.cache/huggingface/hub/
#      Inside that, models are stored in HF's internal structure:
#        models--Systran--faster-whisper-large-v3/
#          refs/main          (text file with commit hash)
#          snapshots/<hash>/  (actual model files)
#          blobs/             (SHA256-named raw files)
#
# DEFAULT_MODEL_DIR controls the 'download_root' parameter of WhisperModel.
# When empty (""), the standard HuggingFace cache is used.
# When set to a path (e.g. "C:\whisper-models"), ALL models are cached there
# in the same HF structure above — each model in its own subfolder.
# This avoids duplicate model copies when running multiple instances.
#
# For fully offline / manual setup, point DEFAULT_MODEL_DIR to a folder
# containing flat model subdirectories:
#   C:\whisper-models\faster-whisper-large-v3\
#     config.json
#     model.bin
#     tokenizer.json
#     vocabulary.txt
# Then use the download script, which handles the layout itself:
#   python scripts/download_model.py            # the default model
#   python scripts/download_model.py --model large-v3-turbo
#
# The two layouts are not interchangeable. The faster-whisper models use the
# HuggingFace models--<repo>/snapshots/<id> structure above; the ONNX models,
# the default included, are written into a flat folder named after the
# repository instead, which is why --output-dir is not simply a cache_dir for
# them.
DEFAULT_MODEL_DIR = ""

FASTER_WHISPER_MODEL_SIZES = (
    "large-v3",
    "large-v3-turbo",  # Multilingual, ~1.6 GB, pruned large-v3 (4 decoder layers)
)

LOCAL_COHERE_V2_MODEL_SIZES = (
    "cohere-transcribe-2.0-nano",
    "cohere-transcribe-2.0",
)

LOCAL_WEBGPU_MODEL_SIZES = (
    "cohere-transcribe-03-2026",
    *LOCAL_COHERE_V2_MODEL_SIZES,
    "granite-speech-5.0-2b",
)

NEMOTRON_MODEL_SIZE = "nemotron-3.5-asr-streaming-0.6b-int4"
LOCAL_NEMOTRON_MODEL_SIZES = (NEMOTRON_MODEL_SIZE,)

# NVIDIA NeMo models served by the pure-Python `onnx-asr` runtime. They need no
# Node.js and no new ONNX Runtime: onnx-asr resolves the same `onnxruntime`
# distribution the app already carries for Nemotron. The ids are declared
# further up, next to `DEFAULT_MODEL_SIZE`, which names one of them.
LOCAL_ONNX_ASR_MODEL_SIZES = (
    PARAKEET_MODEL_SIZE,
    FLUID_SPEECH_PRO_MODEL_SIZE,
)

# IBM Granite Speech 5.0 470M TurboCTC (the multilingual revision of
# 2026-10-21), a community INT8 ONNX export of IBM's CTC encoder. It runs on
# the `onnxruntime` CPU provider the app already ships, with numpy for the
# log-mel features and `tokenizers` (a faster-whisper dependency) for the BPE
# decode -- no Node.js, no onnx-asr, no new dependency. Batch only. It detects
# English, French, German, Spanish, Portuguese, Italian and Japanese itself
# (no language input) and writes punctuated, capitalised text.
#
# The id (declared further up, next to `DEFAULT_MODEL_SIZE`) is not the
# English-only model's, `granite-speech-5.0-470m-turboctc`, now in
# `RETIRED_LOCAL_MODEL_SUCCESSORS`: a new id is what lets the one-time move, its
# notice and its download at start serve a user who selected the English model,
# whose files sit under another repository.
LOCAL_GRANITE_CTC_MODEL_SIZES = (GRANITE_CTC_MODEL_SIZE,)

# The local runtimes that run inside the app's own process on ONNX Runtime.
# Creating their sessions kept the interpreter lock in one piece for
# 1.0-1.9 s, and Nemotron's decoding for up to 0.8 s (2026-11-25,
# `scripts/diagnose_interpreter_stall.py`); faster-whisper stayed at 62 ms
# and the Node runner is another process. While one of these loads -- the
# second group: or decodes -- a pasted transcript is not announced for a
# read receipt (docs/agents/text-insertion.md).
LOCAL_INTERPRETER_HOLDING_LOAD_MODEL_SIZES = (
    LOCAL_NEMOTRON_MODEL_SIZES
    + LOCAL_ONNX_ASR_MODEL_SIZES
    + LOCAL_GRANITE_CTC_MODEL_SIZES
)
LOCAL_INTERPRETER_HOLDING_DECODE_MODEL_SIZES = LOCAL_NEMOTRON_MODEL_SIZES

LOCAL_ONNX_MODEL_SIZES = (
    LOCAL_WEBGPU_MODEL_SIZES
    + LOCAL_NEMOTRON_MODEL_SIZES
    + LOCAL_ONNX_ASR_MODEL_SIZES
    + LOCAL_GRANITE_CTC_MODEL_SIZES
)

# The local models whose runtime takes an execution device. The onnx-asr models
# (Parakeet, Fluid Speech Pro) and Granite Speech 5.0 TurboCTC are CPU-only and ignore the
# policy, so the Settings picker must not claim to control them and a measured
# preference for one would be meaningless. One definition, because the picker,
# the stored preference map and the benchmark all have to answer this question
# the same way.
DEVICE_AWARE_LOCAL_MODELS = LOCAL_WEBGPU_MODEL_SIZES + LOCAL_NEMOTRON_MODEL_SIZES

LOCAL_ONNX_MODEL_PRECISION: dict[str, str] = {
    **dict.fromkeys(LOCAL_WEBGPU_MODEL_SIZES, "q4"),
    NEMOTRON_MODEL_SIZE: "int4",
    PARAKEET_MODEL_SIZE: "int8",
    FLUID_SPEECH_PRO_MODEL_SIZE: "int8",
    GRANITE_CTC_MODEL_SIZE: "int8",
}

LOCAL_ONNX_MODEL_RUNTIME_LABELS: dict[str, str] = {
    **dict.fromkeys(LOCAL_WEBGPU_MODEL_SIZES, "ONNX/WebGPU q4"),
    NEMOTRON_MODEL_SIZE: "ORT GenAI INT4, 560 ms streaming",
    PARAKEET_MODEL_SIZE: "onnx-asr INT8 TDT, CPU",
    FLUID_SPEECH_PRO_MODEL_SIZE: "onnx-asr INT8 TDT, CPU",
    GRANITE_CTC_MODEL_SIZE: "ONNX Runtime INT8 CTC, CPU",
}

LOCAL_WEBGPU_DEVICE_POLICIES = ("auto", "gpu", "cpu", "dml", "webgpu")

# Devices a finished benchmark case can report as its resolved runtime device,
# and therefore the only values a measured preference may hold.
ONNX_MEASURABLE_DEVICES = ("webgpu", "dml", "cpu")

# What `auto` means for the Cohere/Granite Node runtime on Windows. The runner
# computes its own list per platform; this is the Python side's description of
# it, used to decide whether a measured device says anything new.
LOCAL_WEBGPU_AUTO_DEVICE_ORDER = ("webgpu", "dml", "cpu")

# A measured device replaces the default first device only when it was at least
# this much faster. In the six benchmark runs recorded on the development
# machine up to 2026-09-18, the runs of one case differed by a median of 4%
# (31 cases; up to 36% where the first run carried the warm-up), so a gap of a
# few percent says nothing about which device is actually quicker, while a
# reorder costs a model reload. 10% is a design value above that noise, not a
# measured optimum.
MEASURED_DEVICE_MIN_GAIN = 0.10

# Nemotron runs on ONNX Runtime GenAI, which has DirectML and CPU but no WebGPU
# provider, so every GPU-flavoured policy maps onto DirectML for it. Shared by
# the factory and the benchmark so the two cannot disagree about what a policy
# means for this engine.
NEMOTRON_DEVICE_PROVIDER_ORDER: dict[str, tuple[str, ...]] = {
    "auto": ("dml", "cpu"),
    "gpu": ("dml",),
    "dml": ("dml",),
    "webgpu": ("dml",),
    "cpu": ("cpu",),
}


def onnx_auto_device_order(model_size: str) -> tuple[str, ...]:
    """What the `auto` policy tries for ``model_size``, before any preference.

    Empty for a model whose runtime takes no device at all. The two
    device-aware runtimes have different chains -- ORT GenAI has no WebGPU
    provider -- and the factory, the benchmark's winner rule and the note under
    the picker all have to read the same one.
    """
    if model_size in LOCAL_NEMOTRON_MODEL_SIZES:
        return NEMOTRON_DEVICE_PROVIDER_ORDER[DEFAULT_LOCAL_ONNX_DEVICE]
    if model_size in DEVICE_AWARE_LOCAL_MODELS:
        return LOCAL_WEBGPU_AUTO_DEVICE_ORDER
    return ()


def order_with_preferred_device(
    default_order: tuple[str, ...] | list[str],
    preferred: str | None,
) -> tuple[str, ...]:
    """``default_order`` with ``preferred`` moved to the front.

    Unchanged when the preference is empty or names a device this order does
    not contain. Every other device keeps its relative place, so the fallback
    chain after the preferred one is still the normal one.
    """
    order = tuple(default_order)
    device = str(preferred or "").strip().lower()
    if device not in order:
        return order
    return (device, *(item for item in order if item != device))


def effective_preferred_device(
    policy: str,
    preferred: str | None,
    default_order: tuple[str, ...] | list[str],
) -> str:
    """The device ``auto`` should try first, or ``""`` when it changes nothing.

    Empty for a pinned policy (an explicit choice always wins over a
    measurement), for a device this order cannot reach, and for one that
    already leads the order -- there is then nothing to reorder and nothing to
    tell the user, so the command line and the note stay as they were.
    """
    if str(policy or "").strip().lower() != DEFAULT_LOCAL_ONNX_DEVICE:
        return ""
    order = tuple(default_order)
    device = str(preferred or "").strip().lower()
    if device not in order or order[0] == device:
        return ""
    return device


def nemotron_provider_order(
    device_policy: str,
    preferred_device: str = "",
) -> tuple[str, ...]:
    """Provider order for a device policy, defaulting to the auto behaviour.

    ``preferred_device`` is a device a benchmark measured as fastest for this
    model; it only ever reorders the `auto` chain, because
    ``effective_preferred_device`` answers "" for every pinned policy.
    """
    order = NEMOTRON_DEVICE_PROVIDER_ORDER.get(
        str(device_policy or "").strip().lower(), ("dml", "cpu")
    )
    return order_with_preferred_device(
        order,
        effective_preferred_device(device_policy, preferred_device, order),
    )


LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS: dict[str, tuple[str, ...]] = {
    "auto": ("auto",),
    "gpu": ("gpu",),
    "cpu": ("cpu",),
    "gpu,cpu": ("gpu", "cpu"),
    "dml": ("dml",),
    "webgpu": ("webgpu",),
    "all": ("webgpu", "dml", "cpu"),
}

VALID_MODEL_SIZES = FASTER_WHISPER_MODEL_SIZES + LOCAL_ONNX_MODEL_SIZES

# Local models this version no longer offers, each with the model a saved
# selection of it moves to (once, with a tray notice: `SettingsStore.load`).
# The successor is in the same family and runtime where one exists, so a
# streaming selection stays a streaming one. Their files on disk are never
# touched; the Models tab lists the ones still on disk as "no longer offered"
# with Delete as their only action (docs/agents/local-models-and-downloads.md).
RETIRED_LOCAL_MODEL_SUCCESSORS: dict[str, str] = {
    "granite-4.0-1b-speech": "granite-speech-5.0-2b",
    "granite-speech-4.1-2b": "granite-speech-5.0-2b",
    "parakeet-tdt-0.6b-v3-ultra": FLUID_SPEECH_PRO_MODEL_SIZE,
    "granite-speech-5.0-470m-turboctc": GRANITE_CTC_MODEL_SIZE,
    "canary-1b-v2": FLUID_SPEECH_PRO_MODEL_SIZE,
    # Whisper `small` (2026-12-07) moves within its family to the size with the
    # same languages; a smaller successor would drop languages. `tiny` and
    # `base` moved to `small` on 2026-11-25 and now go there directly: a chain
    # would leave their saved choice on a model nobody offers.
    "tiny": "large-v3-turbo",
    "base": "large-v3-turbo",
    "small": "large-v3-turbo",
    "medium": "large-v3-turbo",
    # English only, and on 25 English FLEURS clips (2026-12-08) neither more
    # accurate nor faster than `large-v3-turbo`, which also covers German
    # (docs/agents/local-models-and-downloads.md).
    "distil-large-v3.5": "large-v3-turbo",
}

# The repository each retired model's files came from. Only what lets the
# Models tab find and delete the folder (`_model_cache_dirs` names it exactly,
# so a neighbouring folder is never touched); nothing downloads from these.
RETIRED_LOCAL_MODEL_REPOS: dict[str, str] = {
    "granite-4.0-1b-speech": "onnx-community/granite-4.0-1b-speech-ONNX",
    "granite-speech-4.1-2b": "onnx-community/granite-speech-4.1-2b-ONNX",
    "parakeet-tdt-0.6b-v3-ultra": "Olicorne/parakeet-tdt-0.6b-v3-ultra-onnx",
    "granite-speech-5.0-470m-turboctc": "qwertz92/granite-speech-5.0-470m-turboctc-onnx",
    "canary-1b-v2": "istupakov/canary-1b-v2-onnx",
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "distil-large-v3.5": "distil-whisper/distil-large-v3.5-ct2",
}

# Short model name → HuggingFace repo ID.
# Single source of truth used by local transcribers, download script, and settings.
MODEL_REPO_MAP: dict[str, str] = {
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "cohere-transcribe-03-2026": "onnx-community/cohere-transcribe-03-2026-ONNX",
    "cohere-transcribe-2.0-nano": "onnx-community/cohere-transcribe-2.0-nano-ONNX",
    "cohere-transcribe-2.0": "onnx-community/cohere-transcribe-2.0-ONNX",
    "granite-speech-5.0-2b": "ibm-granite/granite-speech-5.0-2b-ONNX",
    NEMOTRON_MODEL_SIZE: ("onnx-community/nemotron-3.5-asr-streaming-0.6b-onnx-int4"),
    PARAKEET_MODEL_SIZE: "istupakov/parakeet-tdt-0.6b-v3-onnx",
    # The vendor's own ONNX repository, fetched at one pinned revision (see its
    # layout in `local_webgpu_asr`).
    FLUID_SPEECH_PRO_MODEL_SIZE: "FluidVoice-Labs/fluid-speech-pro-onnx",
    GRANITE_CTC_MODEL_SIZE: "qwertz92/granite-speech-5.0-470m-turboctc-multilingual-onnx",
}

LOCAL_MODEL_RUNTIME: dict[str, str] = {
    **dict.fromkeys(FASTER_WHISPER_MODEL_SIZES, "faster-whisper"),
    **dict.fromkeys(LOCAL_WEBGPU_MODEL_SIZES, "onnx-webgpu"),
    **dict.fromkeys(LOCAL_NEMOTRON_MODEL_SIZES, "onnxruntime-genai"),
    **dict.fromkeys(LOCAL_ONNX_ASR_MODEL_SIZES, "onnx-asr"),
    **dict.fromkeys(LOCAL_GRANITE_CTC_MODEL_SIZES, "granite-ctc"),
}

# Approximate model sizes for UI progress estimation.
# Values are decimal megabytes (MB), not MiB.
# Measured against the actual repositories with the download allow-patterns,
# not copied from a model card: the since retired `distil-large-v3.5` was
# listed at 756 MB while its CTranslate2 `model.bin` is 1513 MB, so the
# download bar reached "approx. 100%" at half the transfer and then kept
# counting.
MODEL_ESTIMATED_SIZE_MB: dict[str, int] = {
    "large-v3": 3_091,
    "large-v3-turbo": 1_622,
    # Selectable local ONNX downloads. Cohere and Granite 5.0 2B
    # are q4 Transformers.js packages.
    "cohere-transcribe-03-2026": 2_128,
    "cohere-transcribe-2.0-nano": 547,
    "cohere-transcribe-2.0": 2_289,
    "granite-speech-5.0-2b": 1_730,
    NEMOTRON_MODEL_SIZE: 793,
    # Measured from the int8 download: 670.48 MB.
    PARAKEET_MODEL_SIZE: 670,
    # The files the pinned revision's layout fetches: 800,881,653 bytes (the
    # int8 encoder 746.9 MB and decoder/joint 53.8 MB with their graphs, vocab,
    # config, README, LICENSE and NOTICE).
    FLUID_SPEECH_PRO_MODEL_SIZE: 801,
    # Measured against the repository with this model's allow-patterns applied:
    # 552,442,697 bytes, of which `onnx/model_int8.onnx` is 551,294,349. The
    # fp32 and fp16 graphs beside it (1.76 GiB and 0.88 GiB) are never fetched.
    GRANITE_CTC_MODEL_SIZE: 552,
}


class PinnedFile(NamedTuple):
    """One file of a pinned download: its size in bytes and its SHA-256."""

    size: int
    sha256: str


class PinnedModelFiles(NamedTuple):
    """The Hugging Face commit a model is downloaded at, and every file it
    downloads there."""

    revision: str
    files: dict[str, PinnedFile]

    @property
    def total_bytes(self) -> int:
        return sum(file.size for file in self.files.values())


# These metadata files have identical contents in both Cohere Transcribe 2 exports.
_COHERE_V2_COMMON_PINNED_FILES: dict[str, PinnedFile] = {
    "alignment_tokenizer/tokenizer.json": PinnedFile(
        1640211,
        "408e25243b93fe1e1bf62eb77bc2dece0e969f2a9175d95b0b0ba98aaea40801",
    ),
    "alignment_tokenizer/tokenizer_config.json": PinnedFile(
        269,
        "0c661b8af99274bf302673793b8e85ae90050d330a8be42cf121f61c64c75f68",
    ),
    "chat_template.jinja": PinnedFile(
        1921,
        "54a355aeca36937a3152140f93316847497717c68bdcbd534ec0db154812746c",
    ),
    "generation_config.json": PinnedFile(
        250,
        "66f1c7bee7c16a0ec29b660a9c178693aa3aebc527b5b49491eae5485f947bf4",
    ),
    "preprocessor_config.json": PinnedFile(
        393,
        "e4ba22a863a955dedbb99f1aa6ef3e662b38ba9392c331f3827eb9921ab0a2f1",
    ),
    "processor_config.json": PinnedFile(
        1187,
        "c6b8badb39b4621af0348edf9c2fca088ff178d8b6e664933c5023ced493b773",
    ),
    "special_tokens_map.json": PinnedFile(
        4086,
        "d385b32b139031cd70ae6d5010b6ad47803e4e5e672418a8e2a10353eddb09bf",
    ),
    "tokenizer.json": PinnedFile(
        1816684,
        "e1d0e811976d86979b8d4320d26b52c626b45588b1d9bb39846613bdb054fee5",
    ),
    "tokenizer_config.json": PinnedFile(
        4238,
        "9acb489676f6933e83f121cb0974d1f055b283dca5b7bf7c99cc647c7942abc3",
    ),
}


# The models downloaded at one pinned Hugging Face commit, with the size and
# SHA-256 of every file the app downloads at that commit. Two jobs:
#
# * The commit is what `snapshot_download` fetches, and the names are the
#   download's allow-patterns (`local_webgpu_asr`), so a push to the repository
#   cannot change what a user gets.
# * A ModelScope mirror serves a repository by name at whatever it holds now,
#   uploaded by whoever owns that name there. A mirror copy of one of these
#   models is installed only when the SHA-256 of every file, computed locally
#   over the downloaded bytes, equals this table; the hash the mirror's API
#   reports is used only to skip a copy that cannot match.
#
# `README.md` and `.gitattributes` are not downloaded for these models: the app
# reads neither, and every mirror copy checked on 2026-12-08 carried its own
# version of both (ModelScope rewrites `.gitattributes`; the owner's mirrors
# replace the README), so neither could ever match. Parakeet's `nemo128.onnx`
# is not either: onnx-asr loads its own copy from the package
# (`onnx_asr/preprocessors/data/nemo128.onnx`), never the repository's.
#
# Generated from Hugging Face's own file metadata at each commit (Git LFS
# files carry their SHA-256; plain git files are fetched and checked against
# their git blob id) by `python scripts/pinned_model_files.py`, which prints
# this table and, with `--check`, fails when it differs. Moving a pin means
# editing the revision here, running that script, and re-measuring size and
# accuracy (docs/agents/local-models-and-downloads.md).
PINNED_MODEL_FILES: dict[str, PinnedModelFiles] = {
    "large-v3": PinnedModelFiles(
        "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        {
            "config.json": PinnedFile(
                2394, "a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9"
            ),
            "preprocessor_config.json": PinnedFile(
                340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"
            ),
            "model.bin": PinnedFile(
                3087284237,
                "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1",
            ),
            "tokenizer.json": PinnedFile(
                2480617,
                "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca",
            ),
            "vocabulary.json": PinnedFile(
                1068114,
                "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1",
            ),
        },
    ),
    "large-v3-turbo": PinnedModelFiles(
        "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
        {
            "config.json": PinnedFile(
                2263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"
            ),
            "preprocessor_config.json": PinnedFile(
                340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"
            ),
            "model.bin": PinnedFile(
                1617884929,
                "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da",
            ),
            "tokenizer.json": PinnedFile(
                2710337,
                "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd",
            ),
            "vocabulary.json": PinnedFile(
                1068114,
                "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1",
            ),
        },
    ),
    "cohere-transcribe-2.0-nano": PinnedModelFiles(
        "772ddbc4c50b683b944afd58dc48e1bbc9040797",
        {
            **_COHERE_V2_COMMON_PINNED_FILES,
            "config.json": PinnedFile(
                2312,
                "4d9f603b73edac55973388bf1bbca680b5d1b9f10a600c894cfb928afef840d6",
            ),
            "onnx/decoder_model_merged_q4.onnx": PinnedFile(
                231730,
                "4cfefda868de8c21a6dc61f1b02866fa9a6a2a6adc665f3fa2ed7d7d4aae2a87",
            ),
            "onnx/decoder_model_merged_q4.onnx_data": PinnedFile(
                119590912,
                "f16753ba8f7be5743b85430768d2f956aee6cf88bd16ca858e2234488a385a67",
            ),
            "onnx/encoder_model_q4.onnx": PinnedFile(
                963817,
                "785079b9d128be0c60875457f9d532d54a3877f9872a508618951c5806341030",
            ),
            "onnx/encoder_model_q4.onnx_data": PinnedFile(
                423022036,
                "455bd3e0856f847048a851f46bdbd1ae1b4e270ba2b1f0e9268bfc94a5e4cfaa",
            ),
        },
    ),
    "cohere-transcribe-2.0": PinnedModelFiles(
        "03597dd031704c6ca168d70cfe7026176dd952b5",
        {
            **_COHERE_V2_COMMON_PINNED_FILES,
            "config.json": PinnedFile(
                2314,
                "645d69ec3aa6b45c2075e560cd8e1d47aeabe9cbf226f9dce20592a12b01d697",
            ),
            "onnx/decoder_model_merged_q4.onnx": PinnedFile(
                455346,
                "3feaf38843453f8d214ebfa74fe71fae1f2e34bdbc1a42a4568f53ff6599fb7d",
            ),
            "onnx/decoder_model_merged_q4.onnx_data": PinnedFile(
                161583104,
                "02df5f34e56c9df9731cb07df306f28893d20eeb0f6a605296be9084b0792e3c",
            ),
            "onnx/encoder_model_q4.onnx": PinnedFile(
                2067265,
                "34dbbc4dff74a1cf1e419f65494bad993953e125fa385cf9f32cf12a008773bf",
            ),
            "onnx/encoder_model_q4.onnx_data": PinnedFile(
                1073694164,
                "6e94aa110c11a693595ddbd338454807fb67af1b7c7d4f3113008b278bd3422f",
            ),
            "onnx/encoder_model_q4.onnx_data_1": PinnedFile(
                1047756800,
                "8b083a54bbb5f4acdb043a2465b09b1c3a9fa11807f6bf5d629ba82eeb06f5e7",
            ),
        },
    ),
    "cohere-transcribe-03-2026": PinnedModelFiles(
        "31b1c6211c9000d76b077ddd23b74c9090badeba",
        {
            "config.json": PinnedFile(
                5102, "09cec8fb9a44e8c278b23efd2b8afbf29e560c2eb2b5c1a6b448d8b33a6632bf"
            ),
            "generation_config.json": PinnedFile(
                233, "dd575639e03b2651c2ecad52c1a51e6126d2a516780cfe85e7b4517f05bd9754"
            ),
            "preprocessor_config.json": PinnedFile(
                565, "25dee36a3a47950bbed2e8c7332e99a87f1b3244864db23f972ccd4121eb469d"
            ),
            "processor_config.json": PinnedFile(
                634, "b362db9538c695d84be46232025d8488423bd47a0fa3412d6019ec32c0615940"
            ),
            "tokenizer.json": PinnedFile(
                1152395,
                "e263c0ba13be0f0803705b002756908f84efc6e75a4c273231a01c4371908a2b",
            ),
            "tokenizer_config.json": PinnedFile(
                4549, "4c8fec06c9e195180299db3baa370d0090be68ec611cadcf54c43217a306ca05"
            ),
            "onnx/encoder_model_q4.onnx": PinnedFile(
                1400792,
                "de0f7e2c5f4c2e46e3704704a3cb41153ed45f5af07530b4b1d34f895c36db4b",
            ),
            "onnx/encoder_model_q4.onnx_data": PinnedFile(
                2016067072,
                "c5c668cc8c5951c789893ad25b06c654fc7cced7fb0989ad7ef0fb44a0554ee6",
            ),
            "onnx/decoder_model_merged_q4.onnx": PinnedFile(
                193099,
                "a565cdfa7ad3e12e1149e8cdcf519ade36f9e76c43038471c876c25893f8f8bf",
            ),
            "onnx/decoder_model_merged_q4.onnx_data": PinnedFile(
                108855296,
                "9223643714186378c6aa0c95439d74298ed25d40b43b6737c55c016055ceb1ee",
            ),
        },
    ),
    NEMOTRON_MODEL_SIZE: PinnedModelFiles(
        "8364d9e2dd9da23789b480bdbba9e423717e42ee",
        {
            "audio_processor_config.json": PinnedFile(
                413, "ab28d41eb87ce3922006edeb9c3fad4d5ce451f9a56a12d84f470f02a5ec157b"
            ),
            "decoder.onnx": PinnedFile(
                4696, "6a9f608dcbab71ebd81ffa4c198e82a5b6bb10f1c1830a94c752c5f543454df3"
            ),
            "decoder.onnx.data": PinnedFile(
                59785216,
                "e5fd55cbeeb268f9d383e2ee72735b9fbbb13aea4bc7cd38cb73b8e16f1366c7",
            ),
            "encoder.onnx": PinnedFile(
                2677548,
                "0b05217594ec0bda442e43a90a298ac2471a3bdcea9b169de34214e61a730e17",
            ),
            "encoder.onnx.data": PinnedFile(
                690089984,
                "2f27295855aeb99ab1f8cd2254418d9ad7a087ea8dbe85f5596b4d887ea7d630",
            ),
            "genai_config.json": PinnedFile(
                1892, "39568fbeebbe848696a1e2a01c7f33df000f72c29f2285509fd12442bda9571e"
            ),
            "joint.onnx": PinnedFile(
                2136, "e2c7d2fa40a243bf82eaca36c15698c52129de9361d2875d7f223f67fcd9482d"
            ),
            "joint.onnx.data": PinnedFile(
                37830656,
                "2e0fb1c060f3777a1a76e78d5589dd54f01505a06dffbd2588e315508b402c12",
            ),
            "model_config.json": PinnedFile(
                365, "f41f943eeb1310a89dd58cf3e11e654a8ae1a788fceeb6cd1eacce3a6d081965"
            ),
            "silero_vad.onnx": PinnedFile(
                2243022,
                "a4a068cd6cf1ea8355b84327595838ca748ec29a25bc91fc82e6c299ccdc5808",
            ),
            "tokenizer.json": PinnedFile(
                642525,
                "24e1e8335c8396884a86f06880271376ae46a29381cfc35c82c6295d407acec7",
            ),
            "tokenizer_config.json": PinnedFile(
                183, "ea4b35353f468fea11f436f837d9621a29b4ba9d1c73c1ed0aa5743f5a53919e"
            ),
        },
    ),
    # Pinned 2026-12-08 at the repository's head, unchanged since 2026-02-17,
    # which is the commit every measurement of the model describes.
    PARAKEET_MODEL_SIZE: PinnedModelFiles(
        "8f23f0c03c8761650bdb5b40aaf3e40d2c15f1ce",
        {
            "config.json": PinnedFile(
                97, "666903c76b9798caf2c210afd4f6cd60b08a8dbf9800ec8d7a3bc0d2148ac466"
            ),
            "vocab.txt": PinnedFile(
                93939,
                "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
            ),
            "encoder-model.int8.onnx": PinnedFile(
                652183999,
                "6139d2fa7e1b086097b277c7149725edbab89cc7c7ae64b23c741be4055aff09",
            ),
            "decoder_joint-model.int8.onnx": PinnedFile(
                18202004,
                "eea7483ee3d1a30375daedc8ed83e3960c91b098812127a0d99d1c8977667a70",
            ),
        },
    ),
    FLUID_SPEECH_PRO_MODEL_SIZE: PinnedModelFiles(
        "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581",
        {
            "LICENSE": PinnedFile(
                18657,
                "9ba9550ad48438d0836ddab3da480b3b69ffa0aac7b7878b5a0039e7ab429411",
            ),
            "NOTICE": PinnedFile(
                451, "fb46bca8b337792a755ec6c77e0e33ebd27d181f46540e4b88382d179942625c"
            ),
            "config.json": PinnedFile(
                98, "21565538716b1cb134a096e3df9fa3f27f0470bc09c596d9faa578dc27d945d5"
            ),
            "vocab.txt": PinnedFile(
                93939,
                "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
            ),
            "encoder-model.int8.onnx": PinnedFile(
                955592,
                "07ad77459bd3bb165c2c53e978ed1dfd64c6e129b18af2ec5ee38343be1d4451",
            ),
            "encoder-model.int8.onnx.data": PinnedFile(
                745971712,
                "d2f8bfbb1fa399f207cde85aa3fabee0d67f6730cb31cbf31832c10de69f9c3c",
            ),
            "decoder_joint-model.int8.onnx": PinnedFile(
                8586,
                "59e3ff4b22b6629bc5a23e627daff7697ec232d2d4e6de50597c907f4038bd29",
            ),
            "decoder_joint-model.int8.onnx.data": PinnedFile(
                53817344,
                "3c7a1e90be06acc16d858b989700cdb51f761c6129a45b0bdc0378f2b40a28a4",
            ),
        },
    ),
    GRANITE_CTC_MODEL_SIZE: PinnedModelFiles(
        "208430c2b4f47a7211e6984fbee9f790fac92e60",
        {
            "config.json": PinnedFile(
                921, "aabd64a2da736a1a1c21237c896b71628f6dd7364f1f5ec8a77f5e04b3ef1011"
            ),
            "generation_config.json": PinnedFile(
                153, "ad32e8b87734e621ede4a52e64072a90b42b1599973a7c008efc1268541ea034"
            ),
            "preprocessor_config.json": PinnedFile(
                327, "4ff826570a74cd33092d467b16eb1c5c22c46c6f1b78a35aed1decdf90f4a3fe"
            ),
            "processor_config.json": PinnedFile(
                430, "3d7c14d3ed7a5218b2fd6797eaa5b3aa615c681938bd1734a510d7a6f8c1b9fb"
            ),
            "tokenizer.json": PinnedFile(
                1699784,
                "a1c3ca763ce0690faf0df3456365358547acfdf766122c9e4a69be8e8708042e",
            ),
            "tokenizer_config.json": PinnedFile(
                223, "2f61ece3468bf7ca7a1b6dd3fd5b809814315bea9c298feea035fda4931b9f02"
            ),
            "onnx/model_int8.onnx": PinnedFile(
                551294349,
                "373123d8250a65fe04a4465ab9b2c7b128f3f730831a65a75beee26bef31110f",
            ),
        },
    ),
    "granite-speech-5.0-2b": PinnedModelFiles(
        "a9cf1d13d045d65813b4bc80bde8fdd62db4c35c",
        {
            "chat_template.jinja": PinnedFile(
                193, "e3219da52634178f68696475ea4518ade9d1b5c9a71b825f28312b73afc432c0"
            ),
            "config.json": PinnedFile(
                2589,
                "02b51bee4d1d43b5a97b3790b4bfa6b33eba10615b6e95a3a1b664ddc72ec793",
            ),
            "generation_config.json": PinnedFile(
                234, "49e27b593a1057329889c68003977df06a12b1b2218568644c5bd45d5cba3e82"
            ),
            "preprocessor_config.json": PinnedFile(
                335, "8fe82953593c3bd01c3577e5849f4c659122074e2cca632138892f378f148167"
            ),
            "processor_config.json": PinnedFile(
                415, "a9da8ef4f301c6d189bb5aba7ecf1fa64eee4a752853ae3533d18def74149a27"
            ),
            "tokenizer.json": PinnedFile(
                4131268,
                "66e62df31f24dbae69a580f0eb05966504c8b5946d09bc1efbd1a2da1af5b5af",
            ),
            "tokenizer_config.json": PinnedFile(
                675, "874a26731ee9f4f9932f8e2f21951ce08b36efb5e5b704a58d39d4c21b7a809d"
            ),
            "onnx/audio_encoder_q4.onnx": PinnedFile(
                349494,
                "65ea640f0557bc1c0bed768ed42ee12b0c0afd57ff22a1f202e91345d43f2ad4",
            ),
            "onnx/audio_encoder_q4.onnx_data": PinnedFile(
                658277008,
                "210bf66d52d0c8aced5dd0819f5d0958cd5f2cae75acde163fc49a78c3275a58",
            ),
            "onnx/embed_tokens_q4f16.onnx": PinnedFile(
                1064,
                "5bd332cac37108126d86a686e1683bdcdc3ef62dc02caa99bdadad552a365cea",
            ),
            "onnx/embed_tokens_q4f16.onnx_data": PinnedFile(
                118817952,
                "b265c93bb0628ae21177033fd80bee89859210c9cc0674886ef9a8198ed5c687",
            ),
            "onnx/decoder_model_merged_q4f16.onnx": PinnedFile(
                437192,
                "fff26602eb8fc32e8861ef730b8db8ebdcba588599a6b82f8643aab86641448c",
            ),
            "onnx/decoder_model_merged_q4f16.onnx_data": PinnedFile(
                947786912,
                "74b722b1d979c0457049fb224b93a4d3d8b11e5c008e93d126382f080dedc38e",
            ),
        },
    ),
}

# ModelScope repositories that hold a copy under an ID different from its
# Hugging Face repository. Each host is asked for the Hugging Face ID first.
# The TurboCTC export uses the same ID on both hubs.
MODELSCOPE_EXTRA_REPOS: dict[str, tuple[str, ...]] = {
    PARAKEET_MODEL_SIZE: ("qwertz92/parakeet-tdt-0.6b-v3-onnx",),
    FLUID_SPEECH_PRO_MODEL_SIZE: ("qwertz92/fluid-speech-pro-onnx",),
}


def modelscope_mirror_repos(model_name: str) -> tuple[str, ...]:
    """The ModelScope repository ids asked for `model_name`, in order."""
    return (
        MODEL_REPO_MAP[model_name],
        *MODELSCOPE_EXTRA_REPOS.get(model_name, ()),
    )


LANGUAGE_MODE_LABELS: dict[str, str] = {
    "auto": "Auto",
    "de": "German",
    "en": "English",
    "af": "Afrikaans",
    "am": "Amharic",
    "ar": "Arabic",
    "as": "Assamese",
    "ast": "Asturian",
    "hy": "Armenian",
    "az": "Azerbaijani",
    "ba": "Bashkir",
    "be": "Belarusian",
    "bn": "Bengali",
    "bo": "Tibetan",
    "br": "Breton",
    "bs": "Bosnian",
    "bg": "Bulgarian",
    "ca": "Catalan",
    "yue": "Cantonese",
    "ceb": "Cebuano",
    "ny": "Chichewa",
    "zh": "Chinese",
    "hr": "Croatian",
    "cs": "Czech",
    "da": "Danish",
    "nl": "Dutch",
    "et": "Estonian",
    "eu": "Basque",
    "fi": "Finnish",
    "fo": "Faroese",
    "fr": "French",
    "ff": "Fulah",
    "lg": "Ganda",
    "gl": "Galician",
    "gu": "Gujarati",
    "el": "Greek",
    "he": "Hebrew",
    "ha": "Hausa",
    "haw": "Hawaiian",
    "hi": "Hindi",
    "ht": "Haitian Creole",
    "hu": "Hungarian",
    "is": "Icelandic",
    "id": "Indonesian",
    "ig": "Igbo",
    "ga": "Irish",
    "it": "Italian",
    "ja": "Japanese",
    "jw": "Javanese",
    "ka": "Georgian",
    "kn": "Kannada",
    "kk": "Kazakh",
    "kea": "Kabuverdianu",
    "km": "Khmer",
    "ko": "Korean",
    "ku": "Kurdish",
    "ky": "Kyrgyz",
    "la": "Latin",
    "lb": "Luxembourgish",
    "ln": "Lingala",
    "lo": "Lao",
    "luo": "Luo",
    "lv": "Latvian",
    "lt": "Lithuanian",
    "mk": "Macedonian",
    "ms": "Malay",
    "mg": "Malagasy",
    "ml": "Malayalam",
    "mn": "Mongolian",
    "mr": "Marathi",
    "mi": "Maori",
    "mt": "Maltese",
    "my": "Myanmar",
    "ne": "Nepali",
    "nso": "Northern Sotho",
    "nn": "Nynorsk",
    "no": "Norwegian",
    "oc": "Occitan",
    "or": "Odia",
    "pa": "Punjabi",
    "fa": "Persian",
    "pl": "Polish",
    "ps": "Pashto",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sa": "Sanskrit",
    "sd": "Sindhi",
    "sr": "Serbian",
    "si": "Sinhala",
    "sk": "Slovak",
    "sl": "Slovenian",
    "sn": "Shona",
    "so": "Somali",
    "sq": "Albanian",
    "es": "Spanish",
    "su": "Sundanese",
    "sw": "Swahili",
    "sv": "Swedish",
    "tl": "Tagalog",
    "ta": "Tamil",
    "te": "Telugu",
    "tg": "Tajik",
    "th": "Thai",
    "tk": "Turkmen",
    "tr": "Turkish",
    "tt": "Tatar",
    "uk": "Ukrainian",
    "umb": "Umbundu",
    "ur": "Urdu",
    "uz": "Uzbek",
    "vi": "Vietnamese",
    "cy": "Welsh",
    "wo": "Wolof",
    "xh": "Xhosa",
    "yi": "Yiddish",
    "yo": "Yoruba",
    "zu": "Zulu",
}
VALID_LANGUAGE_MODES = tuple(LANGUAGE_MODE_LABELS)
_NON_WHISPER_LANGUAGE_MODES = frozenset(
    {
        "ast",
        "yue",
        "ceb",
        "ny",
        "ff",
        "lg",
        "ig",
        "ga",
        "kea",
        "ku",
        "ky",
        "luo",
        "nso",
        "or",
        "umb",
        "wo",
        "xh",
        "zu",
    }
)
WHISPER_LANGUAGE_MODES = tuple(
    value for value in VALID_LANGUAGE_MODES if value not in _NON_WHISPER_LANGUAGE_MODES
)
# `gpt-transcribe`'s own guide enumerates no list -- only the code *formats* it
# accepts ("ISO 639-1 codes, such as en, es, and fr", selected ISO 639-3 codes,
# and regional zh locales) plus "The API rejects unsupported or incorrectly
# formatted language codes" -- and points at the Whisper language list, which is
# where this one comes from. A code the model refuses surfaces as the API's own
# error rather than as a wrong transcript.
OPENAI_LANGUAGE_MODES = (
    "auto",
    "de",
    "en",
    "af",
    "ar",
    "hy",
    "az",
    "be",
    "bs",
    "bg",
    "ca",
    "zh",
    "hr",
    "cs",
    "da",
    "nl",
    "et",
    "fi",
    "fr",
    "gl",
    "el",
    "he",
    "hi",
    "hu",
    "is",
    "id",
    "it",
    "ja",
    "kn",
    "kk",
    "ko",
    "lv",
    "lt",
    "mk",
    "ms",
    "mr",
    "mi",
    "ne",
    "no",
    "fa",
    "pl",
    "pt",
    "ro",
    "ru",
    "sr",
    "sk",
    "sl",
    "es",
    "sw",
    "sv",
    "tl",
    "ta",
    "th",
    "tr",
    "uk",
    "ur",
    "vi",
    "cy",
)
ELEVENLABS_LANGUAGE_MODES = (
    "auto",
    "de",
    "en",
    "af",
    "am",
    "ar",
    "hy",
    "as",
    "ast",
    "az",
    "be",
    "bn",
    "bs",
    "bg",
    "my",
    "yue",
    "ca",
    "ceb",
    "ny",
    "hr",
    "cs",
    "da",
    "nl",
    "et",
    "tl",
    "fi",
    "fr",
    "ff",
    "gl",
    "lg",
    "ka",
    "el",
    "gu",
    "ha",
    "he",
    "hi",
    "hu",
    "is",
    "ig",
    "id",
    "ga",
    "it",
    "ja",
    "jw",
    "kea",
    "kn",
    "kk",
    "km",
    "ko",
    "ku",
    "ky",
    "lo",
    "lv",
    "ln",
    "lt",
    "luo",
    "lb",
    "mk",
    "ms",
    "ml",
    "mt",
    "zh",
    "mi",
    "mr",
    "mn",
    "ne",
    "nso",
    "no",
    "oc",
    "or",
    "ps",
    "fa",
    "pl",
    "pt",
    "pa",
    "ro",
    "ru",
    "sr",
    "sn",
    "sd",
    "sk",
    "sl",
    "so",
    "es",
    "sw",
    "sv",
    "ta",
    "tg",
    "te",
    "th",
    "tr",
    "uk",
    "umb",
    "ur",
    "uz",
    "vi",
    "cy",
    "wo",
    "xh",
    "yo",
    "zu",
)

COHERE_LANGUAGE_MODES = (
    "de",
    "en",
    "fr",
    "it",
    "es",
    "pt",
    "el",
    "nl",
    "pl",
    "ar",
    "vi",
    "zh",
    "ja",
    "ko",
)
# Parakeet TDT v3 is implicitly multilingual: onnx-asr accepts a `language`
# argument but the model ignores it (verified: "de" and a bogus code produce
# byte-identical output), so Auto is the only honest choice. Fluid Speech Pro is
# the same architecture behind onnx-asr and gets the same.
PARAKEET_LANGUAGE_MODES = ("auto",)
GRANITE_LANGUAGE_MODES = ("auto", "de", "en", "fr", "es", "pt", "ja")
# Bare app language codes for Nemotron's transcription-ready and broad-coverage
# locales. "no" maps to the official Norwegian Bokmal prompt ID.
NEMOTRON_LANGUAGE_IDS: dict[str, int] = {
    "auto": 101,
    "de": 9,
    "en": 0,
    "es": 3,
    "fr": 8,
    "it": 15,
    "pt": 13,
    "nl": 16,
    "tr": 18,
    "ru": 11,
    "ar": 7,
    "hi": 6,
    "ja": 10,
    "ko": 14,
    "uk": 19,
    "pl": 17,
    "sv": 24,
    "cs": 22,
    "no": 103,
    "da": 25,
    "bg": 30,
    "fi": 26,
    "hr": 29,
    "sk": 28,
    "zh": 4,
    "hu": 23,
    "ro": 20,
    "vi": 33,
    "et": 60,
}
NEMOTRON_LANGUAGE_MODES = tuple(NEMOTRON_LANGUAGE_IDS)
# AssemblyAI-STT-3.7's 32 languages (https://www.assemblyai.com/llms/models.md
# and the `language_codes` list of the streaming WebSocket spec, read
# 2026-11-24; the codes also appear in AssemblyAI's OpenAPI spec). Universal-2
# covers the 99 others and is the separate `universal-2` choice.
ASSEMBLYAI_STT_3_7_LANGUAGE_MODES = (
    "auto",
    "de",
    "en",
    "af",
    "ar",
    "yue",
    "ca",
    "da",
    "nl",
    "et",
    "fi",
    "fr",
    "gl",
    "he",
    "hi",
    "it",
    "ja",
    "ko",
    "zh",
    "mr",
    "no",
    "nn",
    "fa",
    "pt",
    "ro",
    "ru",
    "es",
    "sv",
    "tr",
    "ur",
    "vi",
    "xh",
    "zu",
)
DEEPGRAM_NOVA_3_LANGUAGE_MODES = (
    "auto",
    "de",
    "en",
    "ar",
    "be",
    "bn",
    "bs",
    "bg",
    "ca",
    "zh",
    "hr",
    "cs",
    "da",
    "nl",
    "et",
    "fi",
    "fr",
    "el",
    "gu",
    "he",
    "hi",
    "hu",
    "id",
    "it",
    "ja",
    "kn",
    "ko",
    "lv",
    "lt",
    "mk",
    "ms",
    "mr",
    "no",
    "fa",
    "pl",
    "pt",
    "ro",
    "ru",
    "sr",
    "sk",
    "sl",
    "es",
    "sv",
    "tl",
    "ta",
    "te",
    "th",
    "tr",
    "uk",
    "ur",
    "vi",
)
# Azure LLM Speech (MAI-Transcribe). "auto" uses the model's default
# multilingual mode; selecting a language sends a `locales` hint.
# Copied from the language table on Microsoft's MAI-Transcribe page (read
# 2026-12-09, page updated 2026-12-03): 65 languages for MAI-Transcribe-2.5,
# the only model offered (MAI-Transcribe-2's 60 plus `cy`, `hr`, `jv`, `my` and
# `sr`; 2 and its 1.5 and 1 predecessors are removed). The codes are
# the app's: Azure's `nb`, `fil` and `jv` are `no`, `tl` and `jw` (Whisper's
# code for Javanese) here (`AZURE_LOCALE_OVERRIDES`).
AZURE_MAI_TRANSCRIBE_2_5_LANGUAGE_MODES = (
    "auto",
    "de",
    "en",
    "af",
    "ar",
    "as",
    "az",
    "bg",
    "bn",
    "bs",
    "ca",
    "cs",
    "cy",
    "da",
    "el",
    "es",
    "et",
    "fa",
    "fi",
    "fr",
    "gl",
    "gu",
    "he",
    "hi",
    "hr",
    "hu",
    "hy",
    "id",
    "is",
    "it",
    "ja",
    "jw",
    "kk",
    "kn",
    "ko",
    "lt",
    "lv",
    "mk",
    "ml",
    "mr",
    "ms",
    "my",
    "ne",
    "nl",
    "no",
    "or",
    "pa",
    "pl",
    "pt",
    "ro",
    "ru",
    "sk",
    "sl",
    "sr",
    "sv",
    "sw",
    "ta",
    "te",
    "th",
    "tl",
    "tr",
    "uk",
    "ur",
    "vi",
    "yue",
    "zh",
)
AZURE_LANGUAGE_MODES = AZURE_MAI_TRANSCRIBE_2_5_LANGUAGE_MODES
# App language code -> Azure locale code, where they differ.
AZURE_LOCALE_OVERRIDES: dict[str, str] = {"no": "nb", "tl": "fil", "jw": "jv"}
# Alibaba Fun-ASR (DashScope Model Studio): the Python SDK page's `language_hints`
# list (read 2026-11-24) names 30 codes, German (`de`) among them, and the model
# table lists German for `fun-asr-realtime`; the earlier "no German" reading
# (2026-09-21) is superseded. The seven codes the old list carried beyond it
# (yue, et, ga, lv, lt, mt, sl) are no longer documented and are dropped. "auto"
# uses multilingual mode; a specific language is a language_hints entry.
FUNASR_LANGUAGE_MODES = (
    "auto",
    "zh",
    "en",
    "ja",
    "ko",
    "vi",
    "th",
    "id",
    "ms",
    "tl",
    "hi",
    "ar",
    "fr",
    "de",
    "es",
    "pt",
    "ru",
    "it",
    "nl",
    "sv",
    "da",
    "fi",
    "no",
    "el",
    "pl",
    "cs",
    "hu",
    "ro",
    "bg",
    "hr",
    "sk",
)
# App language code -> Fun-ASR language_hints code, where they differ.
# Most are identical bare codes; this maps only the exceptions.
FUNASR_LANGUAGE_HINTS: dict[str, str] = {}
# Speechmatics batch transcription. The languages page (read 2026-09-27,
# https://docs.speechmatics.com/speech-to-text/languages) lists 62 codes; this
# is every one of them the app has a code for, after `cmn` (Mandarin) is
# mapped to the app's `zh` (`SPEECHMATICS_LANGUAGE_CODES`). Left out: `auto`
# (below), the bilingual and multi-language packs (`ar_en`, `en_ms`, `cmn_en`,
# `cmn_en_ms_ta`, `en_ta`, and `tl`, which is "Tagalog (Filipino) & English
# bilingual"), and `eo`, `ia` and `ug`, which the app has no code for. In
# the order of `VALID_LANGUAGE_MODES`.
SPEECHMATICS_LANGUAGE_MODES = (
    "de",
    "en",
    "ar",
    "ba",
    "be",
    "bn",
    "bg",
    "ca",
    "yue",
    "zh",
    "hr",
    "cs",
    "da",
    "nl",
    "et",
    "eu",
    "fi",
    "fr",
    "gl",
    "el",
    "he",
    "hi",
    "hu",
    "id",
    "ga",
    "it",
    "ja",
    "ko",
    "lv",
    "lt",
    "ms",
    "mn",
    "mr",
    "mt",
    "no",
    "fa",
    "pl",
    "pt",
    "ro",
    "ru",
    "sk",
    "sl",
    "es",
    "sw",
    "sv",
    "ta",
    "th",
    "tr",
    "uk",
    "ur",
    "vi",
    "cy",
)
# Melia 1 "transcribes the individual languages listed here and switches
# between them automatically, without language selection", and "does not
# support the `auto` option" (the same page): the app's Auto is sent as
# `"language": "multi"`, and a chosen language as a `language_hints` entry.
# Enhanced and Standard do take `auto`, but automatic identification needs "at
# least 60 seconds of speech" and rejects the job by default otherwise
# (https://docs.speechmatics.com/speech-to-text/batch/language-identification,
# read 2026-09-27) -- longer than most dictations -- so those two take a chosen
# language only.
SPEECHMATICS_MELIA_LANGUAGE_MODES = ("auto", *SPEECHMATICS_LANGUAGE_MODES)
# App language code -> Speechmatics language code, where they differ.
SPEECHMATICS_LANGUAGE_CODES: dict[str, str] = {"zh": "cmn"}
# The 53 languages both Voxtral 3 transcription models list for file
# transcription (docs.mistral.ai `studio/audio/specs-and-limits/languages`,
# read 2026-11-24; the page says a code outside the list is a 422). Without
# `language` the model detects it.
MISTRAL_LANGUAGE_MODES = (
    "auto",
    "ar",
    "bn",
    "bg",
    "my",
    "ca",
    "zh",
    "cs",
    "da",
    "nl",
    "en",
    "et",
    "tl",
    "fi",
    "fr",
    "de",
    "el",
    "gu",
    "hi",
    "hu",
    "is",
    "id",
    "it",
    "ja",
    "kn",
    "km",
    "ko",
    "lv",
    "lt",
    "lb",
    "mk",
    "ms",
    "ml",
    "mt",
    "mr",
    "no",
    "or",
    "fa",
    "pl",
    "pt",
    "pa",
    "ro",
    "ru",
    "sr",
    "sk",
    "sl",
    "es",
    "sv",
    "ta",
    "te",
    "th",
    "tr",
    "uk",
    "vi",
)
# The 25 languages Muse Voice Transcribe lists, with the English names its
# `languageBias` field takes ("a list of language names, such as
# ["English", "French"]"; https://dev.meta.ai/docs/speech-to-text, read
# 2026-11-26). The page lists no ISO codes, so the app's code -> Meta's name is
# this table; the model is "trained on 70+ languages" but only these are
# validated, and a code outside the table is sent as Auto.
META_LANGUAGE_NAMES: dict[str, str] = {
    "ar": "Arabic",
    "bn": "Bengali",
    "nl": "Dutch",
    "en": "English",
    "fr": "French",
    "de": "German",
    "he": "Hebrew",
    "hi": "Hindi",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "kn": "Kannada",
    "ko": "Korean",
    "ms": "Malay",
    "zh": "Mandarin Chinese",
    "mr": "Marathi",
    "pl": "Polish",
    "pt": "Portuguese",
    "es": "Spanish",
    "tl": "Tagalog",
    "ta": "Tamil",
    "te": "Telugu",
    "th": "Thai",
    "tr": "Turkish",
    "vi": "Vietnamese",
}
META_LANGUAGE_MODES = ("auto", *META_LANGUAGE_NAMES)
# The 60 languages of Soniox's supported-languages page (read 2026-11-26,
# https://docs.soniox.com/stt/concepts/supported-languages.mdx): "all languages
# are available" in the async and the real-time API alike, written as ISO 639-1
# codes, which `language_hints` takes as they are. The app's German and English
# come first, as in every other list; Auto sends no hint.
SONIOX_LANGUAGE_MODES = (
    "auto",
    "de",
    "en",
    "af",
    "sq",
    "ar",
    "az",
    "eu",
    "be",
    "bn",
    "bs",
    "bg",
    "ca",
    "zh",
    "hr",
    "cs",
    "da",
    "nl",
    "et",
    "fi",
    "fr",
    "gl",
    "el",
    "gu",
    "he",
    "hi",
    "hu",
    "id",
    "it",
    "ja",
    "kn",
    "kk",
    "ko",
    "lv",
    "lt",
    "mk",
    "ms",
    "ml",
    "mr",
    "no",
    "fa",
    "pl",
    "pt",
    "pa",
    "ro",
    "ru",
    "sr",
    "sk",
    "sl",
    "es",
    "sw",
    "sv",
    "tl",
    "ta",
    "te",
    "th",
    "tr",
    "uk",
    "ur",
    "vi",
    "cy",
)
# Gemini 3.5 Transcribe's languages (https://aistudio.google.com/docs/
# transcribe.md, "Supported languages", read 2026-12-08): `language_codes` takes
# the BCP-47 codes of that table, so the app's code -> Google's code is this
# map, and Auto sends no code (the model detects the language and handles
# code-switching). Where the table lists several locales of one language, one
# is chosen: the one with the most speakers (`en-US`, `es-419`, `pt-BR`,
# `bn-BD`) and `pa-IN` (Gurmukhi, like `pa-Guru-IN`). The app's `tl` is
# Google's Filipino, `jw` its Javanese, `no` its Bokmal, `zh` its Mandarin
# (Simplified); Aromanian (`rup-BG`) has no app code. Tamil and Urdu are not
# in the table.
GEMINI_LANGUAGE_CODES: dict[str, str] = {
    "de": "de-DE",
    "en": "en-US",
    "af": "af-ZA",
    "am": "am-ET",
    "ar": "ar-EG",
    "as": "as-IN",
    "hy": "hy-AM",
    "az": "az-AZ",
    "be": "be-BY",
    "bn": "bn-BD",
    "bs": "bs-BA",
    "bg": "bg-BG",
    "ca": "ca-ES",
    "yue": "yue-Hant-HK",
    "ceb": "ceb",
    "zh": "cmn-Hans-CN",
    "hr": "hr-HR",
    "cs": "cs-CZ",
    "da": "da-DK",
    "nl": "nl-NL",
    "et": "et-EE",
    "fi": "fi-FI",
    "fr": "fr-FR",
    "gl": "gl-ES",
    "gu": "gu-IN",
    "el": "el-GR",
    "he": "he-IL",
    "ha": "ha-NG",
    "hi": "hi-IN",
    "hu": "hu-HU",
    "is": "is-IS",
    "id": "id-ID",
    "it": "it-IT",
    "ja": "ja-JP",
    "jw": "jv-ID",
    "ka": "ka-GE",
    "kn": "kn-IN",
    "kk": "kk-KZ",
    "kea": "kea-CV",
    "km": "km-KH",
    "ko": "ko-KR",
    "ky": "ky-KG",
    "ln": "ln-CD",
    "lv": "lv-LV",
    "lt": "lt-LT",
    "mk": "mk-MK",
    "ms": "ms-MY",
    "ml": "ml-IN",
    "mn": "mn-MN",
    "mr": "mr-IN",
    "mt": "mt-MT",
    "my": "my-MM",
    "ne": "ne-NP",
    "no": "nb-NO",
    "or": "or-IN",
    "pa": "pa-IN",
    "fa": "fa-IR",
    "pl": "pl-PL",
    "pt": "pt-BR",
    "ro": "ro-RO",
    "ru": "ru-RU",
    "sd": "sd-Arab-IN",
    "sr": "sr-RS",
    "sk": "sk-SK",
    "sl": "sl-SI",
    "es": "es-419",
    "sw": "sw-KE",
    "sv": "sv-SE",
    "tl": "fil-PH",
    "tg": "tg-TJ",
    "te": "te-IN",
    "th": "th-TH",
    "tr": "tr-TR",
    "uk": "uk-UA",
    "uz": "uz-UZ",
    "vi": "vi-VN",
}
GEMINI_LANGUAGE_MODES = ("auto", *GEMINI_LANGUAGE_CODES)
# Only providers with implemented runtime paths should be user-selectable.
VALID_ENGINES = (
    "local",
    "assemblyai",
    "groq",
    "openai",
    "deepgram",
    "elevenlabs",
    "azure",
    "funasr",
    "custom",
    "speechmatics",
    "mistral",
    "meta",
    "openrouter",
    "soniox",
    "gemini",
)
ENGINE_LANGUAGE_MODES: dict[str, tuple[str, ...]] = {
    "local": WHISPER_LANGUAGE_MODES,
    "assemblyai": WHISPER_LANGUAGE_MODES,
    "groq": WHISPER_LANGUAGE_MODES,
    "openai": OPENAI_LANGUAGE_MODES,
    "deepgram": VALID_LANGUAGE_MODES,
    "elevenlabs": ELEVENLABS_LANGUAGE_MODES,
    "azure": AZURE_LANGUAGE_MODES,
    "funasr": FUNASR_LANGUAGE_MODES,
    # A bring-your-own endpoint: which languages work is the served model's
    # business, so every code the app knows is offered and sent as a hint.
    "custom": VALID_LANGUAGE_MODES,
    # OpenRouter forwards to whichever model is picked; its `language` is "an
    # ISO-639-1 code", so every code the app knows is offered as a hint, as for
    # the custom endpoint.
    "openrouter": VALID_LANGUAGE_MODES,
    # The default model's list; Enhanced has its own.
    "speechmatics": SPEECHMATICS_MELIA_LANGUAGE_MODES,
    "mistral": MISTRAL_LANGUAGE_MODES,
    "meta": META_LANGUAGE_MODES,
    "soniox": SONIOX_LANGUAGE_MODES,
    "gemini": GEMINI_LANGUAGE_MODES,
}
# Every local model but Nemotron. The Whisper sizes joined on 2026-12-07, when
# their rolling-window streaming was removed: its live text had 1.7 to 6 times
# the word errors of their batch mode (docs/agents/streaming.md).
LOCAL_BATCH_ONLY_MODELS = (
    FASTER_WHISPER_MODEL_SIZES
    + LOCAL_WEBGPU_MODEL_SIZES
    + LOCAL_ONNX_ASR_MODEL_SIZES
    + LOCAL_GRANITE_CTC_MODEL_SIZES
)
# How a sentence names the local model that streams ("Local (on this PC) with
# NVIDIA Nemotron 3.5"); the start of its picker label, which a test checks.
LOCAL_STREAMING_MODEL_NAME = "NVIDIA Nemotron 3.5"
# Models that take an explicit language. Cohere 03-2026 requires one.
LOCAL_EXPLICIT_LANGUAGE_MODELS = LOCAL_WEBGPU_MODEL_SIZES
MODEL_LANGUAGE_MODES: dict[tuple[str, str], tuple[str, ...]] = {
    ("local", "cohere-transcribe-03-2026"): COHERE_LANGUAGE_MODES,
    **dict.fromkeys(
        (("local", model) for model in LOCAL_COHERE_V2_MODEL_SIZES),
        ("auto", *COHERE_LANGUAGE_MODES),
    ),
    ("local", "granite-speech-5.0-2b"): GRANITE_LANGUAGE_MODES,
    ("local", NEMOTRON_MODEL_SIZE): NEMOTRON_LANGUAGE_MODES,
    ("local", PARAKEET_MODEL_SIZE): PARAKEET_LANGUAGE_MODES,
    ("local", FLUID_SPEECH_PRO_MODEL_SIZE): PARAKEET_LANGUAGE_MODES,
    # No language input: the graph detects the language itself.
    ("local", GRANITE_CTC_MODEL_SIZE): ("auto",),
    ("assemblyai", "assemblyai-stt-3-7"): ASSEMBLYAI_STT_3_7_LANGUAGE_MODES,
    ("assemblyai", "universal-2"): WHISPER_LANGUAGE_MODES,
    ("deepgram", "nova-3"): DEEPGRAM_NOVA_3_LANGUAGE_MODES,
    ("azure", "mai-transcribe-2.5"): AZURE_MAI_TRANSCRIBE_2_5_LANGUAGE_MODES,
    ("funasr", "fun-asr-realtime"): FUNASR_LANGUAGE_MODES,
    ("speechmatics", "melia-1"): SPEECHMATICS_MELIA_LANGUAGE_MODES,
    ("speechmatics", "enhanced"): SPEECHMATICS_LANGUAGE_MODES,
}
STREAMING_ENGINES = (
    "local",
    "assemblyai",
    "deepgram",
    "elevenlabs",
    "soniox",
)  # engines that support streaming mode
VALID_MODES = ("batch", "streaming")
VALID_PASTE_MODES = ("auto", "wm_paste", "send_input")


def supports_streaming(engine: str, model_size: str = "") -> bool:
    normalized_engine = str(engine or "").strip().lower()
    normalized_model = str(model_size or "").strip()
    if normalized_engine not in STREAMING_ENGINES:
        return False
    return not (
        normalized_engine == DEFAULT_ENGINE
        and normalized_model in LOCAL_BATCH_ONLY_MODELS
    )


def streaming_is_experimental(engine: str, model_size: str = "") -> bool:
    """Whether streaming with this selection is still labelled experimental.

    Only local streaming with Nemotron is not: measured on 2026-11-25 it
    reaches its batch mode's word error rate, while the cloud streaming
    engines (not measured) stay experimental (docs/agents/streaming.md).
    """
    normalized_engine = str(engine or "").strip().lower()
    normalized_model = str(model_size or "").strip()
    return not (
        normalized_engine == DEFAULT_ENGINE
        and normalized_model in LOCAL_NEMOTRON_MODEL_SIZES
    )


def language_modes_for_selection(
    engine: str,
    model: str = "",
    mode: str = "batch",
) -> tuple[str, ...]:
    normalized_engine = str(engine or "").strip().lower()
    # A typed cloud model id offers its engine's default model's languages:
    # that is the request it is sent with.
    normalized_model = request_shape_model(normalized_engine, model)
    normalized_mode = str(mode or "").strip().lower()

    if normalized_engine == "assemblyai" and normalized_mode == "streaming":
        # Streaming always runs STT-3.7-Realtime, whatever the batch model is.
        return ASSEMBLYAI_STT_3_7_LANGUAGE_MODES
    model_key = (normalized_engine, normalized_model)
    if model_key in MODEL_LANGUAGE_MODES:
        return MODEL_LANGUAGE_MODES[model_key]
    return ENGINE_LANGUAGE_MODES.get(normalized_engine, VALID_LANGUAGE_MODES)


# --- Who actually receives the custom vocabulary --------------------------
#
# The single source of truth for that question, and the one the settings
# dialog asks. It has to be derived rather than listed, because the answer is
# per *runtime*, not per model: adding a model to LOCAL_MODEL_RUNTIME is what
# decides it, and a hand-written list of model names silently went stale every
# time one was added. `tests/test_custom_vocabulary_support.py` pins these
# against `transcriber/factory.py`, which is where the terms are handed over
# (or not) -- so the two cannot drift.
#
# Remote engines whose request carries the terms: AssemblyAI as
# `keyterms_prompt`, OpenAI as repeated `keywords[]` form fields, Groq as
# `prompt`, Deepgram as its repeated `keyterm`
# query parameter, a custom endpoint as `prompt` (transcription API) or as a
# sentence of its chat instruction, Speechmatics as `additional_vocab`
# entries (Enhanced), Mistral as repeated `context_bias`
# fields, Meta as the `keywords` list of its request part, OpenRouter as the
# multipart `prompt` (honoured by the providers behind it that support
# contextual prompting, ignored by the rest), Soniox as `context.terms`,
# Gemini as `transcription_config.custom_vocabulary`.
# ElevenLabs and Fun-ASR expose no biasing input at all; Azure's
# `phraseList.phrases` is not wired (docs/agents/remote-providers.md).
CUSTOM_VOCABULARY_ENGINES: tuple[str, ...] = (
    "assemblyai",
    "groq",
    "openai",
    "deepgram",
    "custom",
    "speechmatics",
    "mistral",
    "meta",
    "openrouter",
    "soniox",
    "gemini",
)
# A model of one of those engines that has no biasing input. Melia 1:
# "Custom Dictionary: ... Not yet."
# (https://docs.speechmatics.com/speech-to-text/models, read 2026-09-27).
CUSTOM_VOCABULARY_EXCLUDED_MODELS: tuple[tuple[str, str], ...] = (
    ("speechmatics", "melia-1"),
)
# Local runtimes with a biasing input: faster-whisper takes the terms as its
# `initial_prompt`. The onnx-asr (Parakeet, Fluid Speech Pro), ONNX Runtime GenAI
# (Nemotron), Transformers.js (Cohere, Granite ONNX) and Granite CTC runtimes
# have none.
CUSTOM_VOCABULARY_LOCAL_RUNTIMES: tuple[str, ...] = ("faster-whisper",)
# How the supported set is named in a sentence to the user. Written out rather
# than generated: "Whisper models" is what the picker calls the seven
# faster-whisper entries, and a generated list would have to name all seven.
# A test pins that every engine above appears in it.
CUSTOM_VOCABULARY_SUPPORTED_SUMMARY = (
    "Whisper models, OpenAI, Groq, AssemblyAI, Deepgram, Speechmatics "
    "Enhanced, Mistral, Meta, OpenRouter, Soniox, Google Gemini, and a custom "
    "endpoint"
)


def supports_custom_vocabulary(engine: str, model: str = "") -> bool:
    """Whether this engine/model combination is sent the custom vocabulary."""
    normalized_engine = str(engine or "").strip().lower()
    if normalized_engine in CUSTOM_VOCABULARY_ENGINES:
        # A typed id is sent like the default model, vocabulary field included.
        return (
            normalized_engine,
            request_shape_model(normalized_engine, model),
        ) not in CUSTOM_VOCABULARY_EXCLUDED_MODELS
    if normalized_engine in VALID_ENGINES and normalized_engine != DEFAULT_ENGINE:
        return False
    # `local`, and any unknown engine: `create_transcriber` falls back to the
    # local runtimes for those, and an unknown *model* falls through to
    # faster-whisper there, so both answers mirror the factory.
    runtime = LOCAL_MODEL_RUNTIME.get(
        str(model or "").strip(),
        CUSTOM_VOCABULARY_LOCAL_RUNTIMES[0],
    )
    return runtime in CUSTOM_VOCABULARY_LOCAL_RUNTIMES


def parse_custom_vocabulary(raw: str) -> list[str]:
    """Parse the raw custom-vocabulary setting into a list of terms.

    Terms are split on newlines, commas, and semicolons, stripped of
    surrounding whitespace, and empties are dropped. Duplicates are removed
    case-insensitively while preserving the first-seen order and casing.
    The result is capped at ``CUSTOM_VOCABULARY_MAX_TERMS`` terms (silently).
    """
    text = str(raw or "")
    candidates = re.split(r"[\n,;]+", text)

    terms: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        term = candidate.strip()
        if not term:
            continue
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= CUSTOM_VOCABULARY_MAX_TERMS:
            break
    return terms


GROQ_MODELS = ("whisper-large-v3", "whisper-large-v3-turbo")
DEFAULT_GROQ_MODEL = "whisper-large-v3-turbo"

# `gpt-transcribe` is the only OpenAI model offered: "Start with
# gpt-transcribe. This is the recommended model for transcribing recorded
# speech in its original language." (pages read 2026-11-24:
# developers.openai.com/api/docs/guides/speech-to-text and /models/
# gpt-transcribe). `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe`
# (and `gpt-4o-transcribe-diarize`, never offered: no speaker UI) are listed
# on the deprecations page as removed from the API on 2027-02-26, and
# none is better at anything the app uses. `gpt-4o-mini-transcribe` was the
# cheapest, about $0.003/min against $0.0045/min, but OpenAI's pricing page no
# longer lists it, so no figure could be read; a third less is not "far
# cheaper" for a model that disappears in three months. Saved choices of the
# three move to `gpt-transcribe` (`RETIRED_REMOTE_MODELS`). The model's
# realtime sibling, `gpt-live-transcribe`, is a realtime-session model and does
# not answer on this endpoint.
OPENAI_MODELS = ("gpt-transcribe",)
DEFAULT_OPENAI_MODEL = "gpt-transcribe"
# Characters OpenAI refuses inside a `keywords[]` term: "Keep each keyword on
# one line and don't include <, >, a carriage return, or a line feed. The API
# rejects the entire request when it encounters one of these characters."
# `parse_custom_vocabulary` splits on newlines but not on carriage returns, so
# a lone CR inside a line survives its `strip()` and would reach the request.
OPENAI_KEYWORD_FORBIDDEN_CHARACTERS = ("<", ">", "\r", "\n")

# nova-2 is removed (2026-11-24): Deepgram's models page still sells it "for use
# cases with languages not yet supported by nova-3", but every language the app
# offered for it (34) is in nova-3's list (checked against the page's tables
# that day), and nova-3 takes custom vocabulary as `keyterm`. A saved nova-2
# moves to nova-3 (`RETIRED_REMOTE_MODELS`). Flux (conversational, English and 10
# languages) is a voice-agent model, not a dictation one, and is not offered.
DEEPGRAM_MODELS = ("nova-3",)
DEFAULT_DEEPGRAM_MODEL = "nova-3"
# Deepgram limits all `keyterm` values of one request to 500 tokens and answers
# an over-limit pre-recorded request or streaming connection with an error
# ("Keyterm limit exceeded", keyterm page read 2026-11-25). Its tokenizer is not
# public, so the provider estimates (`deepgram_provider.fit_keyterms`) and keeps
# the estimate under this budget: 400, a 20 % margin below the limit.
DEEPGRAM_KEYTERM_TOKEN_BUDGET = 400

# The provider names alone: the engine pickers group them under a "Cloud"
# header (`fill_engine_combo`), so "Remote (...)" around every name repeated
# what the header says. The local entry names where the audio stays rather
# than two runtime names a user does not choose between here. Notices that
# name a provider use the same labels.
ENGINE_LABELS: dict[str, str] = {
    "local": "Local (on this PC)",
    "assemblyai": "AssemblyAI",
    "groq": "Groq",
    "openai": "OpenAI",
    "deepgram": "Deepgram",
    "elevenlabs": "ElevenLabs",
    "azure": "Azure LLM Speech",
    "funasr": "Fun-ASR / Alibaba",
    "speechmatics": "Speechmatics",
    "mistral": "Mistral (Voxtral)",
    "meta": "Meta (Muse Voice)",
    "openrouter": "OpenRouter",
    "soniox": "Soniox",
    "gemini": "Google Gemini",
    "custom": "Custom endpoint",
}


def streaming_engines_phrase() -> str:
    """The engines that can stream, as the engine picker names them, for a
    sentence ("Local (on this PC) with NVIDIA Nemotron 3.5, AssemblyAI, ...
    or Soniox").

    The two notices that tell a user what to pick listed the names by hand
    and left ElevenLabs out when it began to stream. The local entry names its
    one streaming model: the engine alone would promise every local model.
    """
    names = [
        f"{ENGINE_LABELS[engine]} with {LOCAL_STREAMING_MODEL_NAME}"
        if engine == DEFAULT_ENGINE
        else ENGINE_LABELS[engine]
        for engine in STREAMING_ENGINES
    ]
    return f"{', '.join(names[:-1])} or {names[-1]}"


# Remote models the app no longer offers, per engine, each with the model a
# saved choice of it moves to. The owner's rule: the app offers only a
# vendor's newest generation, so a superseded model is removed and a saved
# choice is moved once (`AppSettings.from_dict`; `SettingsStore.load` writes
# the move back, so it happens once) with a tray notice at the next start.
# Every id an earlier release offered is here or in its roster
# (`tests/test_remote_typed_models.py` lists them from the git history): an id
# absent from both is not the app's own old choice but one the user typed, and
# is kept and sent as typed. AssemblyAI's `best`/`nano` tiers and ElevenLabs'
# `scribe_v1` were removed by the vendor (2026-07-09) and move to the newest
# model like any retired id; `universal`, `slam-1` and
# `voxtral-small-transcribe-3-0` are ids of earlier rosters.
RETIRED_REMOTE_MODELS: dict[str, dict[str, str]] = {
    "openai": {
        "whisper-1": "gpt-transcribe",
        "gpt-4o-transcribe": "gpt-transcribe",
        "gpt-4o-mini-transcribe": "gpt-transcribe",
    },
    "deepgram": {"nova-2": "nova-3"},
    "elevenlabs": {"scribe_v2": "scribe_v3", "scribe_v1": "scribe_v3"},
    "mistral": {
        "voxtral-mini-2602": "voxtral-mini-transcribe-3-0",
        "voxtral-small-transcribe-3-0": "voxtral-small-transcribe-3",
    },
    "speechmatics": {"standard": "melia-1"},
    "azure": {
        "mai-transcribe-2": "mai-transcribe-2.5",
        "mai-transcribe-1.5": "mai-transcribe-2.5",
        "mai-transcribe-1": "mai-transcribe-2.5",
    },
    "assemblyai": {
        "universal-3-5-pro": "assemblyai-stt-3-7",
        "universal-3-pro": "assemblyai-stt-3-7",
        # AssemblyAI's own name for Universal-2 before `universal-2`.
        "universal": "universal-2",
        "slam-1": "assemblyai-stt-3-7",
        "best": "assemblyai-stt-3-7",
        "nano": "assemblyai-stt-3-7",
    },
}

# AssemblyAI-STT-3.7 (launched 2026-11-17) replaces Universal-3.5 Pro for
# recorded audio at the same $0.21/h and covers 32 languages instead of 18;
# `universal-2` stays only as the cheaper choice for the other 67 of its 99
# languages (https://www.assemblyai.com/llms/models.md, read 2026-11-24).
# The oldest `assemblyai` SDK this code works with: the version in
# `pyproject.toml` and `requirements-win.txt`. Older ones lack the
# `assemblyai-stt-3-7-realtime` value of the streaming `SpeechModel` enum, so a
# checkout whose packages were not updated after a `git pull` failed with a raw
# validation error in the middle of a dictation
# (`tests/test_assemblyai_stale_sdk.py` keeps this equal to the pin).
ASSEMBLYAI_MIN_SDK_VERSION = "1.10.15"
ASSEMBLYAI_MODELS = (
    "assemblyai-stt-3-7",
    "universal-2",
)
DEFAULT_ASSEMBLYAI_MODEL = "assemblyai-stt-3-7"
# Realtime model. AssemblyAI-STT-3.7-Realtime ($0.30/h, against $0.45/h for
# Universal-3.6 Pro) is the one AssemblyAI describes as for "live conversation
# that ends in a transcript": notetakers, captions. Its `-agent` sibling is the
# voice-agent model (turn-taking, $0.45/h) and is not what dictation needs.
# 32 languages in one stream with automatic detection, so the UI keeps Auto
# only. Pages read 2026-11-24: llms/models.md and docs/streaming/
# select-the-speech-model.md.
ASSEMBLYAI_STREAMING_MODEL = "assemblyai-stt-3-7-realtime"
ASSEMBLYAI_STREAMING_MODEL_LABEL = "AssemblyAI-STT-3.7"

# Data-residency regions (`assemblyai_region`, `deepgram_region`). Each
# provider's default is its default endpoint, i.e. what every build before
# these settings sent. What each choice guarantees, in the vendors' words
# (pages read 2026-10-01):
# - AssemblyAI batch
#   (https://www.assemblyai.com/docs/pre-recorded-audio/select-the-region):
#   "The default endpoint (`api.assemblyai.com`) processes your pre-recorded
#   audio transcription requests in the US region"; "The EU endpoint
#   (`api.eu.assemblyai.com`) guarantees your data never leaves the European
#   Union". There is no separate US batch host, so "auto" and "us" share it.
# - AssemblyAI streaming
#   (https://www.assemblyai.com/docs/streaming/endpoints-and-data-zones): the
#   default `streaming.assemblyai.com` "automatically routes requests to the
#   nearest available region" and "Your data may be processed in any of the
#   US or EU locations"; the data-zone hosts `streaming.us.assemblyai.com`
#   and `streaming.eu.assemblyai.com` "guarantee your data never leaves the
#   specified region". So "auto" streams to the routed host, "us" and "eu"
#   to the data zones (review of 2026-10-01: "us" used to stream to the
#   routed host while the picker said US).
# - Deepgram (https://developers.deepgram.com/reference/custom-endpoints):
#   `api.deepgram.com` is "the default global endpoint", with no residency
#   stated for it, and `api.eu.deepgram.com` routes "traffic through the EU";
#   regional endpoints "use the same API keys". Hence "global", not "us".
#   That page names the REST host; the WebSocket host is the same name with
#   `wss://`, which it does not spell out.
ASSEMBLYAI_REGION_AUTO = "auto"
ASSEMBLYAI_REGION_US = "us"
ASSEMBLYAI_REGION_EU = "eu"
ASSEMBLYAI_REGIONS = (
    ASSEMBLYAI_REGION_AUTO,
    ASSEMBLYAI_REGION_US,
    ASSEMBLYAI_REGION_EU,
)
DEFAULT_ASSEMBLYAI_REGION = ASSEMBLYAI_REGION_AUTO
ASSEMBLYAI_API_BASE_URLS = {
    ASSEMBLYAI_REGION_AUTO: "https://api.assemblyai.com",
    ASSEMBLYAI_REGION_US: "https://api.assemblyai.com",
    ASSEMBLYAI_REGION_EU: "https://api.eu.assemblyai.com",
}
ASSEMBLYAI_STREAMING_HOSTS = {
    ASSEMBLYAI_REGION_AUTO: "streaming.assemblyai.com",
    ASSEMBLYAI_REGION_US: "streaming.us.assemblyai.com",
    ASSEMBLYAI_REGION_EU: "streaming.eu.assemblyai.com",
}
DEEPGRAM_REGION_GLOBAL = "global"
DEEPGRAM_REGION_EU = "eu"
DEEPGRAM_REGIONS = (DEEPGRAM_REGION_GLOBAL, DEEPGRAM_REGION_EU)
DEFAULT_DEEPGRAM_REGION = DEEPGRAM_REGION_GLOBAL
DEEPGRAM_API_HOSTS = {
    DEEPGRAM_REGION_GLOBAL: "api.deepgram.com",
    DEEPGRAM_REGION_EU: "api.eu.deepgram.com",
}


def _known_region(value: object, known: tuple[str, ...], default: str) -> str:
    """A region this build knows; anything else is the provider's default.

    A value this build does not know -- a typo in a hand-edited file, a
    region a newer build added -- must not reach a provider as a host name.
    """
    normalized = str(value or "").strip().lower()
    return normalized if normalized in known else default


def normalize_assemblyai_region(value: object) -> str:
    return _known_region(value, ASSEMBLYAI_REGIONS, DEFAULT_ASSEMBLYAI_REGION)


def normalize_deepgram_region(value: object) -> str:
    return _known_region(value, DEEPGRAM_REGIONS, DEFAULT_DEEPGRAM_REGION)


# Total time one batch job may stay queued/processing before the app gives
# up on it. The SDK's own `wait_for_completion` is `while True:` with no
# bound, so a job AssemblyAI never finishes holds the single transcription
# worker for the rest of the session -- and, because ThreadPoolExecutor's
# exit handler joins its workers, stops the app from exiting at all
# (measured: `shutdown(wait=False, cancel_futures=True)` does not release
# it), leaving a process that still holds the single-instance lock.
# 30 minutes is 10-60x the normal turnaround and covers roughly 85 minutes
# of audio at AssemblyAI's advertised async speed, so no dictation and few
# imports can reach it; one that does fails with its transcript id, which
# can be retrieved from the AssemblyAI dashboard.
ASSEMBLYAI_BATCH_MAX_WAIT_S = 1800.0

# Scribe v3 (2026-11-10) replaces Scribe v2 at the same $0.20/h: "Change
# model_id from scribe_v2 to scribe_v3. Existing request parameters work
# without changes. Scribe v2 remains available." The dictation request
# (`model_id`, `file`, `language_code`) is the same for both. Pages read
# 2026-11-24: elevenlabs.io/docs/overview/models, elevenlabs.io/pricing/api,
# and the `model_id` of `POST /v1/speech-to-text` in api.elevenlabs.io/openapi.json.
ELEVENLABS_MODELS = ("scribe_v3",)
DEFAULT_ELEVENLABS_MODEL = "scribe_v3"
# Streaming runs Scribe v3 Live ($0.22/h against $0.20/h for batch Scribe v3),
# whatever the batch model is; it is not in ELEVENLABS_MODELS, so the batch
# picker never offers it. Protocol and pages read 2026-11-26:
# docs/agents/remote-providers.md, "ElevenLabs realtime streaming".
ELEVENLABS_STREAMING_MODEL = "scribe_v3_live"
ELEVENLABS_STREAMING_MODEL_LABEL = "Scribe v3 Live"
ELEVENLABS_REALTIME_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
# The server commits a segment after this much silence (`commit_strategy=vad`,
# documented range 0.192 to 3.0 s). One second keeps a thinking pause inside
# one segment; nothing was measured (docs/agents/remote-providers.md).
ELEVENLABS_VAD_SILENCE_S = 1.0

# Azure LLM Speech (Microsoft Foundry) enhanced-mode models.
# These are remote, cloud-only models from the Microsoft AI (MAI) team.
# MAI-Transcribe-2.5 only (Microsoft's page, updated 2026-12-03, read 2026-12-09,
# supports 2.5 and 2; microsoft.ai/news/mai-transcribe-2-5 of 2026-12-03 prices
# 2.5 at "$0.10 per hour of audio"). 2.5 covers 65 languages against 2's 60 at
# the same price; 1.5 ($0.36/h, 43 languages) and the deprecated 1 stay retired.
# No 2027 price is published for either (docs/agents/remote-providers.md).
AZURE_SPEECH_MODELS = ("mai-transcribe-2.5",)
DEFAULT_AZURE_SPEECH_MODEL = "mai-transcribe-2.5"
# What `enhancedMode.model` is sent as. Settings store the lower-case id;
# every example on Microsoft's page writes the name this way, and whether the
# service compares case-insensitively is not documented, so the documented
# spelling is the one that is sent.
AZURE_API_MODEL_NAMES: dict[str, str] = {
    "mai-transcribe-2.5": "MAI-Transcribe-2.5",
}
# REST API version for the fast-transcription `:transcribe` endpoint.
AZURE_SPEECH_API_VERSION = "2025-10-15"
# Per-resource endpoint, e.g. "https://<resource>.cognitiveservices.azure.com".
# Empty until the user configures it in Settings.
DEFAULT_AZURE_ENDPOINT = ""

# Alibaba Fun-ASR (DashScope Model Studio). Remote, cloud-only; driven over the
# real-time WebSocket API in a batch fashion. Needs only a DashScope API key.
FUNASR_MODELS = ("fun-asr-realtime",)
DEFAULT_FUNASR_MODEL = "fun-asr-realtime"
# International (Singapore) DashScope inference WebSocket endpoint.
FUNASR_WS_URL_INTL = "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference/"

# Total budget for one Fun-ASR request, matching ASSEMBLYAI_BATCH_MAX_WAIT_S.
# The receive loop had none: `websocket-client` answers a server PING inside
# `recv_data_frame` without returning, and every arriving frame restarts the
# socket timeout, so a service that pings but never sends `task-finished`
# parked the app's single transcription worker forever.
FUNASR_BATCH_MAX_WAIT_S = 1800.0

# Speechmatics batch (SaaS) models, selected by `transcription_config.model`
# (https://docs.speechmatics.com/speech-to-text/models, read 2026-09-27):
# Enhanced "the highest accuracy"; Standard and Melia 1 "High", Melia 1
# multilingual and the cheapest ($0.129/h, read 2026-09-27 on a pricing
# summary; the vendor's pricing page states $0.129 without naming the
# model). Melia 1 is the default because it is the one that transcribes
# without a chosen language, which the app's default Auto needs.
SPEECHMATICS_MELIA_MODEL = "melia-1"
# `standard` is removed (2026-11-24): the models page (read that day) calls
# Melia 1's accuracy "on par with the Standard model", the pricing page lists
# Standard at $0.45/h against Melia 1's $0.24/h (batch), and Enhanced carries
# the same custom dictionary at higher accuracy. Saved choices move to Melia 1.
SPEECHMATICS_MODELS = (SPEECHMATICS_MELIA_MODEL, "enhanced")
DEFAULT_SPEECHMATICS_MODEL = SPEECHMATICS_MELIA_MODEL
# Batch hosts open to every customer
# (https://docs.speechmatics.com/get-started/authentication, read
# 2026-09-27); "EU2 and US2 ... are provided for enterprise customer high
# availability and failover purposes only" and are not offered. "Melia 1
# is available for Batch transcription in the EU and US regions only."
SPEECHMATICS_API_HOSTS = {
    "eu1": "eu1.asr.api.speechmatics.com",
    "us1": "us1.asr.api.speechmatics.com",
    "au1": "au1.asr.api.speechmatics.com",
}
SPEECHMATICS_REGIONS = tuple(SPEECHMATICS_API_HOSTS)
DEFAULT_SPEECHMATICS_REGION = "eu1"
# Melia 1 runs in every region (models page, read 2026-11-24: "Melia 1 is
# available in all regions", with the `au1` batch endpoint listed). The page
# of 2026-09-27 said "EU and US regions only"; the refusal built on that is gone.
# A job's total wait, as for AssemblyAI (`ASSEMBLYAI_BATCH_MAX_WAIT_S`),
# and the pause between status requests: the GET limit is 50 per second,
# so one per second is far inside it.
SPEECHMATICS_BATCH_MAX_WAIT_S = 1800.0
SPEECHMATICS_POLL_INTERVAL_S = 1.0


def normalize_speechmatics_region(value: object) -> str:
    return _known_region(value, SPEECHMATICS_REGIONS, DEFAULT_SPEECHMATICS_REGION)


def normalize_soniox_region(value: object) -> str:
    return _known_region(value, SONIOX_REGIONS, DEFAULT_SONIOX_REGION)


# Voxtral 3 (announced 2026-10-20; mistral.ai/news/voxtral-3 and the model
# cards on docs.mistral.ai, read 2026-11-24). The dated ids, not the
# `-latest` aliases, so the model does not change under the user. Mini is
# $0.0035/min ($0.21/h), Small $0.0040/min ($0.24/h) and slightly more
# accurate (Artificial Analysis, English: 2.1 % against 2.2 %). Mistral's
# model table deprecates `voxtral-mini-2602` (Voxtral Mini Transcribe 2) with
# retirement "05/03/2027" (day/month order not stated there) and names Voxtral
# Mini Transcribe 3 as its alternative. `voxtral-small-2507` is the audio-chat
# model, not a transcription one.
# Ids (pages re-read 2026-11-25): Mini keeps its dated id, which the migration
# table gives as its Model ID with `voxtral-mini-transcribe-3` as an alias. Small
# uses `voxtral-small-transcribe-3`: it is the form in the file-transcription
# page's `model` field ("`voxtral-mini-transcribe-3` or
# `voxtral-small-transcribe-3`"; the examples themselves only use Mini)
# and in the
# migration table's alias column, while that table gives Small's Model ID as
# `voxtral-small-transcribe-latest` and only the models and languages pages
# write `voxtral-small-transcribe-3-0`, so the dated form is not confirmed.
MISTRAL_MODELS = ("voxtral-mini-transcribe-3-0", "voxtral-small-transcribe-3")
DEFAULT_MISTRAL_MODEL = "voxtral-mini-transcribe-3-0"

# Meta Muse Voice Transcribe (launched 2026-09-01), the one model of Meta's
# speech API: `model` is "muse-voice-transcribe-1.0" in the batch request's
# example (https://dev.meta.ai/docs/speech-to-text, read 2026-11-26).
META_MODELS = ("muse-voice-transcribe-1.0",)
DEFAULT_META_MODEL = "muse-voice-transcribe-1.0"

# Soniox (pages and OpenAPI schema read 2026-11-26; `docs/agents/
# remote-providers.md` lists each URL). Two models, one per API: `stt-async-v6`
# for batch (the `soniox_model` setting, the only one offered) and `stt-rt-v6`
# for realtime streaming (`SONIOX_REALTIME_MODEL`, fixed, as AssemblyAI's
# streaming model is). Both released 2026-11-03; the v5 ids are deprecated and
# "will be removed on Dec 15, 2026", so they are not offered.
SONIOX_MODELS = ("stt-async-v6",)
DEFAULT_SONIOX_MODEL = "stt-async-v6"
SONIOX_REALTIME_MODEL = "stt-rt-v6"
# One host pair per project region (https://docs.soniox.com/data-residency.mdx):
# REST for the async API, a WebSocket host for realtime. A project's key works
# in its own region only, and regions other than the US need access requested
# in the Soniox Console, so the US host (the one a plain account has) is the
# default, as the vendor names no default of its own.
SONIOX_API_HOSTS = {
    "us": "api.soniox.com",
    "eu": "api.eu.soniox.com",
    "jp": "api.jp.soniox.com",
    "in": "api.in.soniox.com",
}
SONIOX_REALTIME_HOSTS = {
    "us": "stt-rt.soniox.com",
    "eu": "stt-rt.eu.soniox.com",
    "jp": "stt-rt.jp.soniox.com",
    "in": "stt-rt.in.soniox.com",
}
SONIOX_REGIONS = tuple(SONIOX_API_HOSTS)
DEFAULT_SONIOX_REGION = "us"
# A job's total wait and the pause between status requests, as Speechmatics.
SONIOX_BATCH_MAX_WAIT_S = 1800.0
SONIOX_POLL_INTERVAL_S = 1.0
# "The whole context can be up to 8,000 tokens (about 10,000 characters)", else
# `invalid_request` (https://docs.soniox.com/stt/concepts/context.mdx). The
# terms are kept under 8,000 characters, a margin for the JSON around them.
SONIOX_CONTEXT_MAX_CHARS = 8000

# OpenRouter's transcription endpoint (https://openrouter.ai/docs/api/
# api-reference/stt/create-transcription.md, read 2026-11-26). The base URL is
# fixed. The model is free text with a list the user refreshes
# (`OPENROUTER_MODELS_QUERY`: the public list of models with a transcription
# output, 30 on 2026-11-26, against 469 chat models in the plain list); no
# roster is kept here, because the list moves faster than a release (the
# research of 2026-11-24 found two vendors' new models missing a week or two
# after launch). The default is OpenAI's current model, `openai/gpt-transcribe`,
# which is in that list on 2026-11-26 and costs $0.27/h there.
OPENROUTER_API_BASE = "https://openrouter.ai/api/v1"
OPENROUTER_MODELS_QUERY = "output_modalities=transcription"
DEFAULT_OPENROUTER_MODEL = "openai/gpt-transcribe"

# Google's speech-to-text model, Gemini 3.5 Transcribe (pages read 2026-12-08:
# https://aistudio.google.com/docs/models/gemini-3.5-transcribe.md and
# https://aistudio.google.com/docs/transcribe.md), called through the
# Interactions API with `generation_config.transcription_config`; its live
# sibling `gemini-3.5-transcribe-live` (a WebSocket session) is not built yet.
# Google's model list marks no transcription model (its entries carry
# `supportedGenerationMethods` only, and this one says `generateContent`, like
# every chat model), so the engine has no Refresh list; an id can be typed.
GEMINI_MODELS = ("gemini-3.5-transcribe",)
DEFAULT_GEMINI_MODEL = "gemini-3.5-transcribe"
# "Supply up to 1,000 terms in the `custom_vocabulary` array (best results are
# typically achieved with up to 100 terms)"; the app's own cap,
# `CUSTOM_VOCABULARY_MAX_TERMS`, is below both.
GEMINI_CUSTOM_VOCABULARY_MAX_TERMS = 1000

# --- Cloud model rosters, typed model ids and model lists -------------------
#
# Each cloud engine with a roster: the models this app version was built and
# tested against, offered in the Model picker. A vendor's new model reaches the
# user before the next release in two ways (docs/agents/remote-providers.md,
# "A typed model id"): the picker takes an id typed by hand, and "Refresh list"
# asks the vendor's model list for ids the roster lacks. Nothing changes the
# selection by itself: a typed id is sent exactly as typed, with the request
# shape of the engine's default model (`request_shape_model`), and is never
# moved or corrected; only a retired id the app knows moves
# (`RETIRED_REMOTE_MODELS`).
REMOTE_MODEL_ROSTERS: dict[str, tuple[str, ...]] = {
    "groq": GROQ_MODELS,
    "openai": OPENAI_MODELS,
    "deepgram": DEEPGRAM_MODELS,
    "assemblyai": ASSEMBLYAI_MODELS,
    "elevenlabs": ELEVENLABS_MODELS,
    "azure": AZURE_SPEECH_MODELS,
    "funasr": FUNASR_MODELS,
    "speechmatics": SPEECHMATICS_MODELS,
    "mistral": MISTRAL_MODELS,
    "meta": META_MODELS,
    "soniox": SONIOX_MODELS,
    "gemini": GEMINI_MODELS,
}
DEFAULT_REMOTE_MODELS: dict[str, str] = {
    "groq": DEFAULT_GROQ_MODEL,
    "openai": DEFAULT_OPENAI_MODEL,
    "deepgram": DEFAULT_DEEPGRAM_MODEL,
    "assemblyai": DEFAULT_ASSEMBLYAI_MODEL,
    "elevenlabs": DEFAULT_ELEVENLABS_MODEL,
    "azure": DEFAULT_AZURE_SPEECH_MODEL,
    "funasr": DEFAULT_FUNASR_MODEL,
    "speechmatics": DEFAULT_SPEECHMATICS_MODEL,
    "mistral": DEFAULT_MISTRAL_MODEL,
    "meta": DEFAULT_META_MODEL,
    "soniox": DEFAULT_SONIOX_MODEL,
    "gemini": DEFAULT_GEMINI_MODEL,
}
# What "Refresh list" does not offer from a vendor's list, besides current and
# retired ids, their dated snapshots and `-latest` aliases
# (`offered_listed_model`): the id prefixes of model families older than the
# roster, per engine. A prefix matches an id equal to it or continuing with a
# character that is not a letter or digit, so `nova-2` covers `nova-2-medical`
# and not `nova-20`. Date-coded ids are listed whole: a prefix like
# `voxtral-mini-2` would also swallow next year's `voxtral-mini-2612`. A
# roster change updates this tuple in the same commit. Only the engines of
# `REMOTE_MODEL_LIST_ENGINES` need one.
REMOTE_MODEL_OLDER_FAMILIES: dict[str, tuple[str, ...]] = {
    # whisper-1, gpt-4o-transcribe(-diarize), gpt-4o-mini-transcribe and
    # their dated snapshots.
    "openai": ("whisper", "gpt-4o", "gpt-4", "gpt-3"),
    # Nova-2 and Nova-1 with their domain variants, the Enhanced and Base
    # tiers and Deepgram's hosted Whisper.
    "deepgram": (
        "nova-2",
        "nova-general",
        "nova-phonecall",
        "enhanced",
        "base",
        "whisper",
    ),
    "groq": ("distil-whisper", "whisper-large-v1", "whisper-large-v2"),
    # Voxtral Mini and Small 2507, named by date (Mini 2602, Transcribe 2, is
    # retired and so never offered).
    "mistral": ("voxtral-mini-2507", "voxtral-small-2507"),
    "meta": (),
    "soniox": (
        "stt-async-preview",
        "stt-async-v1",
        "stt-async-v2",
        "stt-async-v3",
        "stt-async-v4",
        "stt-async-v5",
    ),
}
# The cloud engines whose vendor documents an endpoint that lists its models,
# so the Model row offers "Refresh list" (`transcriber/model_listing.py` holds
# each vendor's endpoint and how it tells a speech-to-text model apart; the
# per-vendor findings with URLs are in docs/agents/remote-providers.md). The
# custom endpoint and OpenRouter list theirs through
# `settings_store.LISTED_MODEL_ENGINES`. The others publish no usable list:
# AssemblyAI, ElevenLabs (its list documents no speech-to-text marker),
# Azure (its list holds batch base models, not MAI-Transcribe), Fun-ASR (the
# Singapore list needs a workspace host the app does not know), Speechmatics
# and Google Gemini (no field tells a transcription model from a chat model).
REMOTE_MODEL_LIST_ENGINES: tuple[str, ...] = (
    "groq",
    "openai",
    "deepgram",
    "mistral",
    "meta",
    "soniox",
)


def known_remote_model(engine: str, value: object) -> str:
    """The current or retired id of ``engine`` that ``value`` names, compared
    without case and surrounding blanks; "" for any other value."""
    if not isinstance(value, str):
        return ""
    folded = value.strip().casefold()
    if not folded:
        return ""
    normalized = str(engine or "").strip().lower()
    for known in (
        *REMOTE_MODEL_ROSTERS.get(normalized, ()),
        *RETIRED_REMOTE_MODELS.get(normalized, {}),
    ):
        if known.casefold() == folded:
            return known
    return ""


def retired_remote_successor(engine: str, value: object) -> str:
    """The model a retired id of ``engine`` moves to; "" for any other id."""
    normalized = str(engine or "").strip().lower()
    return RETIRED_REMOTE_MODELS.get(normalized, {}).get(
        known_remote_model(normalized, value), ""
    )


def remote_model_choice(engine: str, value: object) -> str:
    """The model id a roster engine is asked for, from a stored or passed value.

    An id equal to a current or retired one except for case or surrounding
    blanks is that id; a retired id moves to its successor; a blank or a value
    that is not text is the engine's default; any other id is kept exactly as
    typed (stripped of surrounding blanks).
    """
    normalized = str(engine or "").strip().lower()
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return DEFAULT_REMOTE_MODELS.get(normalized, "")
    known = known_remote_model(normalized, text)
    if not known:
        return text
    return RETIRED_REMOTE_MODELS.get(normalized, {}).get(known, known)


def is_typed_remote_model(engine: str, model: str) -> bool:
    """Whether ``model`` is an id neither in ``engine``'s roster nor retired,
    i.e. typed by hand or picked from a model list, and so not tested with
    this version."""
    normalized = str(engine or "").strip().lower()
    text = str(model or "").strip()
    return (
        normalized in REMOTE_MODEL_ROSTERS
        and bool(text)
        and not known_remote_model(normalized, text)
    )


def request_shape_model(engine: str, model: str) -> str:
    """The roster model whose request a model id is sent with.

    A roster id is its own (a retired one its successor's); a typed id is sent
    the way the engine's default model is (its languages, its vocabulary
    field, its request options), so the one id the user typed is the only
    thing that differs.
    """
    normalized = str(engine or "").strip().lower()
    text = str(model or "").strip()
    if normalized not in REMOTE_MODEL_ROSTERS or not text:
        return text
    if is_typed_remote_model(normalized, text):
        return DEFAULT_REMOTE_MODELS[normalized]
    return remote_model_choice(normalized, text)


# A dated snapshot suffix: -2025-03-20, -20250320, -2507.
_DATED_SUFFIX = re.compile(r"[-_.]?(?:\d{4}-\d{2}-\d{2}|\d{8}|\d{4})$")


def offered_listed_model(engine: str, model: str) -> bool:
    """Whether "Refresh list" offers ``model`` from ``engine``'s vendor list.

    Not a current or retired id (in any case), not a dated snapshot or a
    `-latest` alias of one, not an alias at all (which model it points to is
    the vendor's to change), and not of a family older than the roster
    (`REMOTE_MODEL_OLDER_FAMILIES`). What is left may be a new model; the app
    cannot know, so it is labelled as untested, never as new.
    """
    normalized = str(engine or "").strip().lower()
    text = str(model or "").strip()
    folded = text.casefold()
    if normalized not in REMOTE_MODEL_ROSTERS or not text:
        return False
    if known_remote_model(normalized, text) or folded.endswith("latest"):
        return False
    undated = _DATED_SUFFIX.sub("", folded)
    if undated != folded and known_remote_model(normalized, undated):
        return False
    return not any(
        _is_of_family(folded, prefix.casefold())
        for prefix in REMOTE_MODEL_OLDER_FAMILIES.get(normalized, ())
    )


MODEL_ID_SHOWN_MAX_CHARS = 80


def shown_model_id(model: object) -> str:
    """A typed model id as a note quotes it: without control characters and
    at most `MODEL_ID_SHOWN_MAX_CHARS` long, so a pasted blob cannot fill the
    note or break its lines."""
    text = "".join(char for char in str(model or "") if char.isprintable()).strip()
    if len(text) <= MODEL_ID_SHOWN_MAX_CHARS:
        return text
    return text[: MODEL_ID_SHOWN_MAX_CHARS - 3].rstrip() + "..."


def _is_of_family(model: str, prefix: str) -> bool:
    """Whether ``model`` is ``prefix`` or continues it after a separator."""
    if not model.startswith(prefix):
        return False
    rest = model[len(prefix) :]
    return not rest or not rest[0].isalnum()


# A bring-your-own OpenAI-compatible endpoint: a LiteLLM or vLLM gateway, a
# local speech server, or any host that speaks the OpenAI REST shapes. The
# base URL, the model and the API style are the user's; nothing is validated
# against a list, because the endpoint decides what it offers.
DEFAULT_CUSTOM_ENDPOINT = ""
DEFAULT_CUSTOM_MODEL = ""
# `transcriptions`: `POST {base}/audio/transcriptions`, the OpenAI speech API.
# `chat`: `POST {base}/chat/completions` with an `input_audio` content part,
# for gateways that route audio only to a multimodal LLM.
CUSTOM_API_MODE_TRANSCRIPTIONS = "transcriptions"
CUSTOM_API_MODE_CHAT = "chat"
CUSTOM_API_MODES = (CUSTOM_API_MODE_TRANSCRIPTIONS, CUSTOM_API_MODE_CHAT)
DEFAULT_CUSTOM_API_MODE = CUSTOM_API_MODE_TRANSCRIPTIONS
DEFAULT_CUSTOM_KEY_COMMAND = ""
# How long a token printed by the key command is reused. Short-lived gateway
# tokens typically live an hour or two; five minutes keeps the command (which
# can take a couple of seconds) off most dictations without holding a token
# near its expiry. A 401 re-runs the command once regardless.
CUSTOM_KEY_COMMAND_TTL_S = 300.0
CUSTOM_KEY_COMMAND_TIMEOUT_S = 30.0
# How long a key command that exited 0 with nothing on stdout is still waited
# for while a descendant holds its pipes: a wrapper may start the real tool
# without waiting (`start /b`, `Start-Process` without `-Wait`) and that tool
# prints the token a moment later; az and gcloud answer within about 2 s.
# Longer would hold the token lock and the dictation for a forgotten
# background process; after it the call fails "printed no token" with the
# helper's stderr, not with the whole timeout.
CUSTOM_KEY_COMMAND_LATE_TOKEN_GRACE_S = 3.0

# --- How much audio one remote batch request carries ----------------------
#
# The app records 16 kHz mono 16-bit WAV, 1.92 MB per minute, and sends the
# recording as it is. A recording longer than its engine's bound, or larger
# than its byte cap, goes out in consecutive parts cut at quiet points
# (`transcriber/_audio_parts.py`), because past these limits the provider
# refuses the request -- or, for the two token-capped OpenAI models, returns a
# transcript cut short that reads like a complete one. The parts are split,
# not compressed: compressing would need an encoder dependency, and OpenAI
# does not even accept FLAC. The vendors' own pages were read on 2026-09-27.
#
# Each engine has both a seconds bound and a byte cap. The seconds are chosen
# for the app's 16 kHz WAV, which reaches them well before the cap; an
# imported WAV at 44.1 or 48 kHz is encoded at its own rate and carries up to
# three times the bytes per second, so the cap is what bounds its parts.
#
# An engine without an entry is sent whole: Deepgram takes 2 GB, ElevenLabs
# 3 GB / 10 h and AssemblyAI 2.2 GB / 10 h, past any dictation, and Fun-ASR
# streams the recording over a WebSocket.
#
# OpenAI takes 25 MB per file, about 13 minutes of this WAV. `gpt-transcribe`
# states no token cap, and ten minutes also stays below the 1,400 s duration
# cap that is reported second-hand only.
OPENAI_MAX_PART_SECONDS = 600.0
# The speech-to-text guide: "Files can be up to 25 MB." Read as decimal
# megabytes, the smaller of the two readings.
OPENAI_MAX_REQUEST_BYTES = 25_000_000
# Groq's speech-to-text page lists "Max File Size: 25 MB (free tier), 100MB
# (dev tier)" and, separately, "Max Attachment File Size: 25 MB. If you need to
# process larger files, use the `url` parameter" (read 2026-09-27): an upload,
# which is what the app sends, is held to 25 MB on every tier.
GROQ_MAX_PART_SECONDS = 600.0
# As decimal megabytes, the smaller of the two readings.
GROQ_MAX_REQUEST_BYTES = 25_000_000
# The fast-transcription REST reference: "shorter than 2 hours ... smaller
# than 250 MB" (the quotas page says 5 h / 500 MB; the smaller is taken).
# 250 MB is about 130 minutes of this WAV, so an hour stays under both.
AZURE_MAX_PART_SECONDS = 3600.0
# The same REST reference (2025-10-15): "shorter than 2 hours in audio
# duration and smaller than 250 MB in size."
AZURE_MAX_REQUEST_BYTES = 250_000_000
# A custom endpoint in its transcription-API style is held to OpenAI's
# limits, the API it imitates; a server that accepts more loses nothing but a
# seam every ten minutes.
CUSTOM_MAX_PART_SECONDS = OPENAI_MAX_PART_SECONDS
CUSTOM_MAX_REQUEST_BYTES = OPENAI_MAX_REQUEST_BYTES
# Its chat style sends the WAV base64-encoded inside a JSON body, which grows
# it by a third, and a multimodal LLM writes the transcript as output tokens:
# five minutes and 15 MB of raw WAV (about 20 MB of request) stay inside what
# gateways and model output limits commonly allow.
CUSTOM_CHAT_MAX_PART_SECONDS = 300.0
CUSTOM_CHAT_MAX_REQUEST_BYTES = 15_000_000
# Speechmatics: a file "less than 1 GB in size or the job will be rejected"
# (https://docs.speechmatics.com/speech-to-text/batch/limits, read
# 2026-09-27), and no duration limit is stated. Half an hour per job keeps
# one job's turnaround well inside `SPEECHMATICS_BATCH_MAX_WAIT_S`.
SPEECHMATICS_MAX_PART_SECONDS = 1800.0
SPEECHMATICS_MAX_REQUEST_BYTES = 999_000_000
# Mistral: "Maximum audio duration: 60 minutes", "Maximum file size: 500
# MB" (https://docs.mistral.ai/resources/known-limitations, read
# 2026-09-27). The request is synchronous, so half an hour per part keeps
# one request well inside its socket timeout.
MISTRAL_MAX_PART_SECONDS = 1800.0
MISTRAL_MAX_REQUEST_BYTES = 500_000_000
# Meta: "Maximum duration: 10 minutes" and "Maximum request body: 32 MB"
# (https://dev.meta.ai/docs/speech-to-text, read 2026-11-26); a longer
# recording is a 400, a larger body a 413. The bound sits 10 s under the
# documented one, since the page does not say whether the limit is read
# inclusively, and the bytes are read as decimal megabytes, the smaller of the
# two readings. 590 s of the app's 16 kHz WAV is 18.9 MB, of a 24 kHz one 28.3.
META_MAX_PART_SECONDS = 590.0
META_MAX_REQUEST_BYTES = 32_000_000
# OpenRouter's transcription endpoint (docs read 2026-11-26): "Max 25 MB" for
# an uploaded file, and "Upstream providers time out after 60 seconds per
# request ... Split recordings that take more than about a minute to
# process". How long a model needs per minute of audio is not stated, so the
# parts are the custom endpoint's chat style's 300 s (9.6 MB of the app's WAV):
# short enough that a part is a fraction of a minute of work for a speech
# model, long enough that a dictation is rarely split. The bytes are the
# documented 25 MB, read as decimal megabytes.
OPENROUTER_MAX_PART_SECONDS = CUSTOM_CHAT_MAX_PART_SECONDS
OPENROUTER_MAX_REQUEST_BYTES = 25_000_000
# Soniox: "File duration: 300 minutes. This is fixed and can't be increased"
# (https://docs.soniox.com/stt/async/limits-and-quotas.mdx, read 2026-11-26); a
# longer file fails the job with `invalid_audio_file`. No per-file size limit
# is published (the upload's 400 names one without a figure), and the request
# is built in memory, so a part is one hour and 250 MB (130 minutes of the
# app's WAV): a dictation never reaches it, a long import is cut at quiet
# points well inside both documented bounds.
SONIOX_MAX_PART_SECONDS = 3600.0
SONIOX_MAX_REQUEST_BYTES = 250_000_000
# Gemini 3.5 Transcribe: "Standard unary requests support audio files up to 1
# hour", and "Audio exceeding these limits is truncated at the limit while
# still returning `status: "completed"`, so split longer recordings into chunks
# of 30 minutes or less" (https://aistudio.google.com/docs/transcribe.md, read
# 2026-12-08). The audio goes inline, base64 in a JSON body, and inline data is
# "100 MB per request or payload" (https://aistudio.google.com/docs/
# file-input-methods.md): an hour of the app's WAV (115 MB, 154 MB as base64)
# would not fit. So a part is the documented 30 minutes, 57.6 MB of the app's
# WAV and 77 MB as base64. The byte cap is the inline limit as raw WAV: 72 MB
# is 96 MB as base64, with room for the JSON around it.
GEMINI_MAX_PART_SECONDS = 1800.0
GEMINI_MAX_REQUEST_BYTES = 72_000_000
REMOTE_BATCH_MAX_PART_SECONDS: dict[str, float] = {
    "openai": OPENAI_MAX_PART_SECONDS,
    "groq": GROQ_MAX_PART_SECONDS,
    "azure": AZURE_MAX_PART_SECONDS,
    "custom": CUSTOM_MAX_PART_SECONDS,
    "speechmatics": SPEECHMATICS_MAX_PART_SECONDS,
    "mistral": MISTRAL_MAX_PART_SECONDS,
    "meta": META_MAX_PART_SECONDS,
    "openrouter": OPENROUTER_MAX_PART_SECONDS,
    "soniox": SONIOX_MAX_PART_SECONDS,
    "gemini": GEMINI_MAX_PART_SECONDS,
}
REMOTE_BATCH_MAX_REQUEST_BYTES: dict[str, int] = {
    "openai": OPENAI_MAX_REQUEST_BYTES,
    "groq": GROQ_MAX_REQUEST_BYTES,
    "azure": AZURE_MAX_REQUEST_BYTES,
    "custom": CUSTOM_MAX_REQUEST_BYTES,
    "speechmatics": SPEECHMATICS_MAX_REQUEST_BYTES,
    "mistral": MISTRAL_MAX_REQUEST_BYTES,
    "meta": META_MAX_REQUEST_BYTES,
    "openrouter": OPENROUTER_MAX_REQUEST_BYTES,
    "soniox": SONIOX_MAX_REQUEST_BYTES,
    "gemini": GEMINI_MAX_REQUEST_BYTES,
}
# An API style whose limit differs from its engine's: (engine, api_mode) ->
# (seconds, bytes). Only the custom endpoint has more than one style.
REMOTE_BATCH_API_MODE_LIMITS: dict[tuple[str, str], tuple[float, int]] = {
    ("custom", CUSTOM_API_MODE_CHAT): (
        CUSTOM_CHAT_MAX_PART_SECONDS,
        CUSTOM_CHAT_MAX_REQUEST_BYTES,
    ),
}


class RemotePartLimit(NamedTuple):
    """How much audio one batch request of an engine carries: at most
    `seconds` of it, in a file of at most `max_bytes`."""

    seconds: float
    max_bytes: int


def remote_batch_part_limit(
    engine: str, model: str = "", api_mode: str = ""
) -> RemotePartLimit | None:
    """The limit one batch request of this engine and model is held to, or
    None when the recording is always sent whole.

    The single answer every provider asks: a new one adds its entries above
    and passes this to `transcribe_in_parts` (`transcriber/_audio_parts.py`).
    The byte cap is read strictly, so an engine given a seconds bound without
    a cap fails loudly instead of being sent with no cap at all.
    """
    normalized_engine = str(engine or "").strip().lower()
    api_mode_limit = REMOTE_BATCH_API_MODE_LIMITS.get(
        (normalized_engine, str(api_mode or "").strip().lower())
    )
    if api_mode_limit is not None:
        return RemotePartLimit(seconds=api_mode_limit[0], max_bytes=api_mode_limit[1])
    seconds = REMOTE_BATCH_MAX_PART_SECONDS.get(normalized_engine)
    if seconds is None:
        return None
    return RemotePartLimit(
        seconds=seconds,
        max_bytes=REMOTE_BATCH_MAX_REQUEST_BYTES[normalized_engine],
    )


AUDIO_SAMPLE_RATE = 16_000
AUDIO_CHANNELS = 1
AUDIO_BLOCK_DURATION_MS = 100
# PortAudio input buffer (its "suggested latency") for every microphone stream.
# While the callback thread is not scheduled -- 100% CPU, an endpoint scanner,
# another thread holding the GIL -- the device keeps capturing into this
# buffer, and whatever does not fit is lost. Measured 2026-10-10 on HomeBase
# with the callback blocked for 10 s: the device default ("high": 0.18 s on
# MME, 0.01 s on WASAPI; about 0.1-0.2 s in effect with the 100 ms block)
# lost 10.1 s (MME) and 9.9 s (WASAPI, without even
# setting the overflow flag); 12 s lost nothing. Unstalled, every size from
# "high" to 30 s delivered the same frames with the same first-callback delay
# (110-175 ms) on all ten MME and WASAPI inputs there: a callback still comes
# every block, the buffer only fills while nobody drains it. 20 s is twice the
# longest stall reported from the field (about 10 s at 100% CPU).
AUDIO_INPUT_BUFFER_S = 20.0
# The share of AUDIO_INPUT_BUFFER_S a stream is relied on to hold. WASAPI on
# the real HyperX microphone held about 18 s of the 20 s request (an 18 s
# stall lost 0.10 s, a 24 s stall 6.0 s), set no overflow flag and reported
# `stream.latency` 20.1 (review round 3, 2026-10-10). A gap between blocks
# this long is therefore evidence of a loss, and no more pre-attach audio
# than this counts towards a stop.
AUDIO_BUFFER_EVIDENCE_RATIO = 0.85
# A successfully started PortAudio input stream should deliver a callback well
# before this. Past it the first-callback watchdog logs the stall, and aborts
# at once only when PortAudio says the stream is no longer active: a starved
# callback thread delivers late, not never, and its audio waits in the buffer.
AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS = 2_000
# Without a single callback by then the recording is aborted as dead. Below
# AUDIO_INPUT_BUFFER_S, so a burst that comes just before it still holds every
# frame since the start.
AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS = 12_000
# How often a running recording's capture health is checked on the Qt thread
# (`DictationController._on_capture_health_tick`): a stream that stopped
# calling back mid-recording, or one that has sent only digital silence.
# A stall uses the two limits above: past the first the overlay warns (and a
# stream PortAudio reports stopped ends the recording), past the second the
# recording ends and what was captured is transcribed. The owner's log
# (1029 recordings, 2026-10..11) never had a gap between blocks above 358 ms
# (99.5 % at most 104 ms with 100 ms blocks), so 2 s is 5.6x the worst one,
# and a starved callback thread's burst still fits the buffer at 12 s.
AUDIO_CAPTURE_HEALTH_POLL_MS = 500
# A tick that comes this much later than the poll interval means the process
# did not run (system sleep, a Qt thread held by a modal wait): the stall
# clock restarts there, so time asleep never counts as a stalled microphone.
AUDIO_CAPTURE_HEALTH_SUSPEND_S = 2.0
# A recording that has delivered nothing but digital silence
# (`AUDIO_NO_SIGNAL_LEVEL`) since it started says so on the overlay after this
# much audio. In the owner's log (1029 recordings) all but two live ones were
# above -78 dBFS in their first second; two had a first second at -96/-97 and
# signal in the second (the hint shows briefly and clears, which is true:
# the microphone sent zeros for that second); the twelve dead ones stayed at
# -97 dBFS throughout. The hint only paints, so a short threshold costs
# nothing when it is wrong.
AUDIO_NO_SIGNAL_HINT_S = 1.5
# The same line once sound had been seen in the recording: digital silence
# for this long after it (a dead endpoint mid-session -- the owner's appeared
# 31-221 s after an output-device change -- or a headset's noise gate). A
# live microphone in a pause sends room tone, 0.0006-0.0034 in the owner's
# measurements and never below 0.0009 for a whole recording, not exact
# zeros; 3 s is twice the start threshold, so an ordinary pause between
# sentences on a noise-gated headset does not flash the line, and a longer
# one gets a line that is true (no sound arrives) and only paints.
AUDIO_NO_SIGNAL_AFTER_SOUND_S = 3.0
# `recording_start_timing` is a warning from here on: a microphone open, or the
# wait from the record hotkey press to the running capture, this long loses
# the first words of anyone who starts speaking at the press.
RECORDING_START_SLOW_MS = 500
# A stop finds the captured audio behind the wall clock by more than this
# (plus AUDIO_BACKLOG_DRIFT_PER_S of the recording's length, for a device clock
# that runs apart from the PC's) only when the callback thread is behind: on a
# healthy stream the gap is the first-callback delay plus one block, at most
# about 0.3 s. The stop then waits for the backlog, at most
# AUDIO_STOP_DRAIN_MAX_S on the Qt thread, because stopping the stream
# discards what is still buffered.
AUDIO_BACKLOG_TOLERANCE_S = 0.5
AUDIO_BACKLOG_DRIFT_PER_S = 0.002
AUDIO_STOP_DRAIN_MAX_S = 3.0
# Past AUDIO_STOP_DRAIN_MAX_S the wait goes on, up to the first-callback hard
# limit, while blocks keep coming: one arrived within the last
# AUDIO_STEADY_MAX_GAP_BLOCKS block lengths, or the audio received in the last
# AUDIO_STOP_DRAIN_PACE_WINDOW_S exceeds this many times the wall time (a
# burst catching up, which a short pause in it does not end). Under
# contention MME drained a burst at about twice real time (review round 2,
# 2026-10-10), so a long backlog outlasted the 3 s while it was arriving.
AUDIO_STOP_DRAIN_CATCH_UP_RATE = 1.25
AUDIO_STOP_DRAIN_PACE_WINDOW_S = 1.0
# Audio lost for good (a stall longer than the buffer, a driver that refused
# it) leaves the audio behind the wall clock for the rest of the recording;
# that gap is not a backlog. It is told apart by the arrival pace: once this
# many consecutive gaps between blocks span the audio they carry within the
# ratio bounds below, no gap longer than AUDIO_STEADY_MAX_GAP_BLOCKS blocks,
# the stream is caught up and its deficit can be "settled" (with evidence of a
# loss, see `_CaptureTiming._settle`). Ten gaps (one second)
# and not one: under load a burst's blocks came 46-130 ms apart on the real MME
# microphone (31 ms idle), so a single block-length gap occurs mid-burst; and a
# device that delivers blocks in pairs (gaps of ~0 and ~200 ms) is steady over
# ten gaps although no single gap is one block long. Measured 2026-10-10.
AUDIO_STEADY_PACE_GAPS = 10
AUDIO_STEADY_PACE_MIN_RATIO = 0.9
AUDIO_STEADY_PACE_MAX_RATIO = 1.1
AUDIO_STEADY_MAX_GAP_BLOCKS = 2.5
# Windows raises several MMDevice notifications for one physical event (per
# role, per endpoint); coalesce them before re-enumerating devices and
# restarting the warm microphone stream.
AUDIO_DEVICE_CHANGE_SETTLE_MS = 600
# Empty string = follow the Windows default input device at every stream open.
DEFAULT_INPUT_DEVICE_NAME = ""
# Consecutive failed live inserts before a streaming session gives up. A single
# failure is usually transient — the user is holding a modifier key, so the
# injected Ctrl+V would arrive as Ctrl+Alt+V — and ending the whole dictation
# for that is far worse than skipping one update and retrying on the next
# partial. A genuinely dead target still ends the session, just not instantly.
#
# Kept small on purpose: each attempt runs on the Qt thread and a held modifier
# costs the full PASTE_MODIFIER_RELEASE_TIMEOUT_S (1.5 s) before it fails, so a
# large limit turns a stuck target into seconds of unresponsive UI — the very
# thing the off-thread handshake work was fixing. Three attempts absorb the
# transient case at a bounded ~4.5 s worst case.
# How long the finalizer waits for an in-flight provider handshake before
# stopping the stream anyway. Deepgram's own connect wait is 8 s, so this has to
# exceed it or the common case would time out; the bound exists only so a
# provider that never returns cannot hang the finalize forever.
STREAMING_CONNECT_JOIN_TIMEOUT_S = 15.0

STREAMING_LIVE_INSERT_RETRY_LIMIT = 3

# Failed recordings kept in memory for Retry besides the newest one (the
# Retry slot). A later failure pushes the slot's holder behind it instead of
# replacing it, and a success of the slot's own recording brings the next
# newest forward; past this many the oldest is dropped (its audio is only
# in memory, so the cap bounds the memory a run of failures can hold).
RETRY_OLDER_FAILURES_MAX = 2

# How much audio may pile up while a remote streaming provider is still
# completing its network handshake. Deepgram waits up to 8 s for its socket and
# the AssemblyAI SDK connects synchronously, so the microphone is opened first
# and the first seconds of speech are buffered until the stream is ready.
# 16 kHz mono 16-bit is 32 kB/s, so this ceiling is about 60 s of audio; it only
# exists so a connection that never completes cannot grow without bound.
STREAMING_PRECONNECT_BUFFER_MAX_BYTES = 2_000_000
# How long the preconnect flush waits for room in a provider's own send queue,
# per chunk. Deepgram's queue holds 32 chunks (3.2 s of audio) against the
# 62.5 s this buffer may hold, and the flush used to burst through it: measured,
# 33 `put_nowait` calls complete in about 45 us, roughly a hundredth of
# CPython's 5 ms thread switch interval, so the sender thread was never
# scheduled during the burst and chunk 33 was rejected -- failing the dictation
# on a socket that had just connected. The flush runs on the connect worker
# thread, not on the PortAudio callback, so it is allowed to wait; the
# microphone callback keeps its nonblocking path. Five seconds is well past the
# 3.2 s the queue itself represents, so only a sender that has genuinely
# stopped draining reaches it.
STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S = 5.0
STREAMING_STABLE_WORD_GUARD = 1
STREAMING_REVISION_WORD_WINDOW = 1
STREAMING_OVERLAY_MAX_CHARS = 180
STREAMING_LIVE_INSERT_ENABLED = True
# Whether losing focus ENDS a live stream, or only suspends insertion.
#
# It used to end it. Live insertion writes at the caret, so once another
# window is in front the words would land in the wrong document -- but
# throwing the whole session away for that is far more disruptive than the
# problem: people switch windows mid-thought, and the rest of the dictation
# was simply gone. With this False the session keeps recording, nothing is
# pasted while the target is not in front, and everything is delivered when
# the recording stops. Set it back to True for the old hard abort.
STREAMING_ABORT_ON_FOCUS_CHANGE = False
STREAMING_FOCUS_POLL_MS = 25
STREAMING_BEEP_ON_ABORT = True
STREAMING_ABORT_BEEP_HZ = 900
STREAMING_ABORT_BEEP_DURATION_MS = 120
STREAMING_ABORT_JOIN_TIMEOUT_S = 0.2

VAD_ENERGY_THRESHOLD = 0.02
DEFAULT_VAD_ENERGY_THRESHOLD = VAD_ENERGY_THRESHOLD
VAD_ENERGY_THRESHOLD_MIN = 0.003
VAD_ENERGY_THRESHOLD_MAX = 0.1
VAD_MIN_SPEECH_MS = 120
VAD_MAX_SILENCE_MS = 700

# Silence gate: skip transcription entirely when the recording's loudest
# 100 ms window stays below the threshold, so speech models cannot
# hallucinate words from silence. Opt-in and deliberately tuned well below
# the VAD default so whispering into a good microphone still passes; the
# measured peak level is logged on every batch stop to make tuning easy.
# On by default: it is the only hallucination guard that covers every engine.
# The Cohere/Granite runtime has no no-speech probability and no VAD at all, so
# a silent recording is decoded into fluent invented text. The gate measures
# the *loudest* 100 ms window against a very low threshold (~-48 dBFS), which
# whispering clears comfortably, and a gated recording stays recoverable.
DEFAULT_SILENCE_GATE_ENABLED = True
DEFAULT_SILENCE_GATE_THRESHOLD = 0.004
SILENCE_GATE_THRESHOLD_MIN = 0.0005
SILENCE_GATE_THRESHOLD_MAX = 0.1
SILENCE_GATE_WINDOW_MS = 100
# A recording, or every block of one so far, whose loudest 100 ms stays below
# this RMS level holds no signal at all: a muted or dead capture endpoint, not
# a quiet room. Measured on the owner's log (2026-10..11, 1029 recordings with
# per-second levels, 664 with the loudest-100 ms level): ten recordings at
# 0.0000 (below 0.00005; about -97 dBFS in every second, sub-LSB noise that
# the 16-bit WAV turns into zeros), six of them right after an output-endpoint
# change; the next quietest recording measured 0.0009, and the silence gate's
# 26 silent room recordings measured 0.0006-0.0034. 0.0001 (-80 dBFS) is 9x
# below the quietest live microphone and twice the highest dead one.
AUDIO_NO_SIGNAL_LEVEL = 0.0001

# A speech check beside the two energy gates: the Silero VAD v6 graph that
# faster-whisper ships (`silero_vad.py` says where and why). It scores every
# 32 ms window for speech, which loudness cannot do -- a knuckle knock and a
# short word measure the same longest energy run (0.10 s against 0.085-0.18 s
# in 20 ms buckets, measured for the removed Whisper streaming gate;
# docs/learning-log.md). It can only take a decision away from an energy
# gate, never make one: audio it cannot measure is left to the energy gate
# alone.
#
# Every figure below is the highest window probability in the audio, measured
# on 2026-09-27..10-01 with that graph (faster-whisper 1.2.1, ONNX Runtime
# 1.30.0, CPU, one thread). Three properties of the graph decide the design:
#   - The score of non-speech is not a fixed number. It moves with where the
#     audio starts on the 32 ms grid, with the noise seed and with where the
#     event falls: a knuckle knock scored 0.064-0.227 over 50 seeds, white
#     room tone at -42 dBFS 0.043-0.159. Speech at a normal level holds still
#     (the owner's recordings move by at most 0.018 across eight grid
#     offsets). So every non-speech figure here is a range or a count of
#     seeds/offsets, never one value.
#   - The score depends on level. Speech whose loudest 100 ms is 0.0005 --
#     the quietest level the Audio tab lets the silence gate admit,
#     SILENCE_GATE_THRESHOLD_MIN -- scores as low as 0.027 as recorded, and
#     the lowest scores come from a high crest: a transient far louder than
#     the speech sets the recording's level while the speech stays quiet
#     (crest up to 51.6 in the dictation clips, at most 3.8 in LibriSpeech).
#   - A copy of the audio amplified by 8 and clipped to full scale restores
#     that speech (0.25 or more) and lifts non-speech far less.
#
# Real speech, batch (the whole recording from its start, worst of 8 grid
# offsets unless stated):
#   - 493 of the owner's recordings that pass the level gate: lowest 0.938,
#     1st percentile 0.981, median 0.995. (Aggregates only; the recordings
#     were read, never copied.)
#   - 20 LibriSpeech dev-clean clips and 5 German/English dictation clips,
#     attenuated by up to 42 dB and kept while the level gate admits them:
#     at -30 dB 18 pass, lowest 0.992; at -34 dB 8, lowest 0.984; at -38 dB
#     only a 192 s clip passes, at 0.688 (0.140 at its worst offset), 0.996
#     amplified.
#   - A quiet microphone: 37 excerpts (the 20 LibriSpeech clips and 17 of the
#     dictation clips, 15 s each) scaled so their loudest 100 ms is L, plus
#     no transient: as recorded the lowest is 0.027 / 0.045 / 0.096 / 0.160
#     at L = 0.0005 / 0.00075 / 0.001 / 0.0015 (3 / 2 / 1 / 0 below the batch
#     cut), amplified by 8 0.246 / 0.253 / 0.271 / 0.381 (none below).
#   - The six LibriSpeech words of tests/data scaled to L = 0.0005 and ended
#     by a key clack that lifts them over the default level gate (grid offset
#     0): five of six score 0.060-0.143 as recorded, every one 0.808 or more
#     amplified.
#   - Speech whose loudest 100 ms is 0.0003, below every settable threshold,
#     lifted over the level gate by a key clack (50 cases, worst of 8
#     offsets): as recorded 18-19 of 50 below the batch cut, lowest 0.025;
#     amplified none, lowest 0.980. faster-whisper medium transcribed 13 of
#     those 18 within 80 % word agreement of its own transcript of the clip
#     at full level, Parakeet TDT 1 of 18. This is the case that rules out a
#     check on the recording as recorded alone.
# Non-speech, SYNTHETIC (seeded signals built for the calibration, not
# recordings). Batch, offsets of 8 below the cut, as recorded / with the
# amplified copy as well: white room tone -48 dBFS 8/4, -42 dBFS 8/3, pink
# -36 dBFS 8/6, fan-like low-pass noise 3/0 and 3/1, mains hum 6/6, 5 ms
# click 8/7, key clack 8/5, knuckle knock 6/4, door latch 8/4, heavy thump
# 8/2, mouse double click 8/8, typing 80 / 120 / 160 wpm 8/7, 8/3, 8/0, chair
# creak 5/1, cough-like burst 8/4, 318 Hz tone 2/0, 1 kHz beep 7/5. At grid
# offset 0 over 50 seeds (the tests' fixtures): thump after a pause skipped
# 50 as recorded / 32 with both, knock 45 / 1, room tone -42 dBFS 49 / 40,
# -48 dBFS 50 / 38.
#
# A window counts as speech at Silero's own default. Used for the logged
# speech seconds and the batch scan's early stop, not for either decision.
SILERO_SPEECH_PROBABILITY = 0.5
# Batch: a recording that passed the level gate is skipped only when a
# COMPLETE scan stays below this as recorded AND a complete scan of the copy
# amplified by SILERO_BATCH_QUIET_SPEECH_GAIN stays below it too. 0.15 sits
# under every real-speech case above once the amplified scan is included
# (lowest 0.246) and over most of the transients. The cut and the second scan
# are placed for the speech side, not to catch every noise: a dictation
# wrongly skipped is lost until the user retries it by hand, a missed noise
# costs what it cost before this check existed. The price is visible above:
# with both scans a knock is skipped 1 time in 50 instead of 45, typing at
# 160 wpm never, a thump 32 times in 50.
SILERO_BATCH_MIN_PROBABILITY = 0.15
# The amplification of the second batch scan. It is the ratio of the default
# silence-gate threshold to the lowest one the Audio tab allows
# (DEFAULT_SILENCE_GATE_THRESHOLD / SILENCE_GATE_THRESHOLD_MIN = 8): speech
# at the quietest admissible level is scored as if it had reached the default
# gate's level. Measured gains 2 and 4 restore less of the quiet speech
# (gain 4: lowest 0.230 at L = 0.0005), 8 is the smallest that restored every
# case above.
SILERO_BATCH_QUIET_SPEECH_GAIN = 8.0
# The batch scan runs on the Qt thread at every stop the level gate admits
# while the gate is on, so it is bounded.
# Measured on a Ryzen 5 7600X, warm, from the WAV bytes: audio with no speech
# costs about 1.5-1.7 ms per second scanned per scan, while speech settles
# the natural scan after about 3 s whatever the length (4-11 ms for 10 s,
# 60 s and ten minutes, over two sessions) and no second scan runs. The scan
# stops once this much speech is found and never scans past the budget. A
# speechless recording within the budget pays both scans: 31 ms for 10 s,
# 92 ms for 30 s (2026-10-01). A scan that stopped for either reason is
# incomplete, and an incomplete scan never skips: the unscanned rest may hold
# the speech, so a speechless recording longer than the budget is transcribed
# as before (46 ms for 60 s, one scan). Building the session costs 29 ms
# when ONNX Runtime is already loaded (onnx-asr, Nemotron and Granite CTC
# load it) and 123-275 ms when it still has to be imported (four fresh
# interpreters); it happens once, on a daemon thread (`start_loading`), never
# inside a stop.
SILERO_BATCH_STOP_AFTER_SPEECH_S = 1.0
SILERO_BATCH_MAX_SCAN_S = 30.0
# A session load that failed is retried after this long, not never: the file
# held for a moment by a scanner or a backup tool would otherwise switch the
# check off until the app restarts, and every stop retrying it would pay and
# log the failure each time.
SILERO_LOAD_RETRY_S = 60.0

OVERLAY_WIDTH = 396
OVERLAY_HEIGHT = 98
OVERLAY_MAX_HEIGHT = OVERLAY_HEIGHT * 4
# When the transcription queue is visible the overlay may grow taller than the
# normal transcript cap, but it stays bounded (and scrolls beyond this) instead
# of expanding to full screen height.
OVERLAY_QUEUE_MAX_HEIGHT = OVERLAY_HEIGHT * 6
OVERLAY_MARGIN_X = 24
OVERLAY_MARGIN_Y = 24
OVERLAY_DETAIL_MIN_HEIGHT = 42
# Compact states (Idle/Listening/Processing) used to pin the detail area to the
# minimum, which silently clipped anything longer than two lines — most visibly
# the startup hotkey notice, which explains a fallback binding and is exactly
# the text a user must be able to read. Compact now grows to fit, up to this
# cap, and only scrolls beyond it.
OVERLAY_COMPACT_DETAIL_MAX_HEIGHT = 108
# Minimum visible height of the scrollable queue panel before it scrolls.
OVERLAY_QUEUE_MIN_HEIGHT = 96
# How long the overlay is brought to the foreground (temporary topmost) after a
# result so a floating overlay is actually seen: a brief glance on success, a
# longer window on errors/insert failures so the transcript can be copied.
OVERLAY_RESULT_REVEAL_MS = 2500
# How long a confirmation ("copied to clipboard") stays before the overlay
# returns to its idle hint.
OVERLAY_NOTICE_MS = 2200
OVERLAY_ERROR_REVEAL_MS = 9000
OVERLAY_INITIAL_DETAIL = "Press hotkey to start dictation"
# Overlay error states offer one follow-up action. "insert" replaces Retry
# (which re-transcribes) with Insert when the transcription succeeded and only
# the insertion failed, because there is no failed transcription to retry then.
OVERLAY_ERROR_ACTION_INSERT = "insert"
# The tray menu's cancel entry, named by the preload's progress line when no
# cancel hotkey reaches the download and the overlay's slot holds Insert.
TRAY_CANCEL_ACTION_LABEL = "Cancel current action"
# The tray menu's re-paste entry, named by the reports of transcripts that are
# still waiting to be inserted, which is what that entry inserts first.
TRAY_REPASTE_ACTION_LABEL = "Insert transcript again"
# The longest tray notification text Windows shows (`NOTIFYICONDATAW.szInfo`
# holds 256 characters with its terminator); `win_tray_icon` cuts anything
# longer, and a text composed for the tray is sized to fit whole.
TRAY_MESSAGE_MAX_CHARS = 255
# The progress line while a source checkout's JavaScript packages update
# (`transcriber._node_packages`): a dictation's start shows it as reported,
# and the startup preload's line shows it in place of "Loading ...".
NODE_PACKAGES_UPDATING_TEXT = (
    "Updating the JavaScript packages for Cohere/Granite to match this "
    "version of the app (once per update, can take a few minutes)."
)
# The two kinds of row the overlay's queue panel shows: a transcription still
# running or queued (its button cancels it), and a finished transcript whose
# paste failed or may have failed (its button dismisses the row; the text
# stays in history).
QUEUE_ROW_KIND_TRANSCRIPTION = "transcription"
QUEUE_ROW_KIND_UNDELIVERED = "undelivered"
# An Error state that must offer NO action at all. `None` cannot express
# this: the action slot treats "not Insert" as Retry, so passing None gave
# the user a Retry button on a transcript that had already been inserted --
# and Retry re-transcribes the last *failed* recording, which may be an
# entirely different one, pasting it on top.
OVERLAY_ERROR_ACTION_NONE = "none"
# A transcript that exists but is not (surely) in its window is a warning, not
# an error: nothing failed that Retry could redo, and the text is safe in
# history. The overlay keeps the Error *state* for every control and check but
# paints it burnt orange under one of these two words instead of the red
# "Error", which stays for failures that left no transcript. "Not inserted":
# the paste failed or its target does not look like a text field (Insert is
# offered). "Check window": the paste keystroke went out and only the cleanup
# failed, so the text is most likely in the window (no Insert, never pasted
# twice).
OVERLAY_WARNING_NOT_INSERTED = "Not inserted"
OVERLAY_WARNING_CHECK_WINDOW = "Check window"
# A recording whose microphone sends nothing (no blocks for seconds) or only
# digital silence: painted over Listening, which it stays (2026-11-24).
OVERLAY_WARNING_NO_SIGNAL = "No signal"
OVERLAY_WARNING_LABELS = (
    OVERLAY_WARNING_NOT_INSERTED,
    OVERLAY_WARNING_CHECK_WINDOW,
    OVERLAY_WARNING_NO_SIGNAL,
)
OVERLAY_OPACITY_MIN_PERCENT = 25
OVERLAY_OPACITY_MAX_PERCENT = 100
DEFAULT_OVERLAY_OPACITY_PERCENT = OVERLAY_OPACITY_MAX_PERCENT
VALID_OVERLAY_CORNERS = (
    "top-right",
    "top-left",
    "bottom-right",
    "bottom-left",
)
DEFAULT_OVERLAY_CORNER = "top-right"
OVERLAY_STATE_COLORS = {
    "Idle": "#2f3a4a",
    "Listening": "#1b5e20",
    # The wait before "Speak now": not the Listening green, because nothing is
    # recorded until the microphone is open (owner, 2026-10-09).
    "Starting": "#2f3a4a",
    "Processing": "#0d47a1",
    "Done": "#4e342e",
    "Error": "#b71c1c",
    # The warning of `OVERLAY_WARNING_LABELS` (owner's decision 2026-10-17).
    # White text on it is 6.1:1; the not-inserted badge's amber (#ffb300) is
    # 3.4:1 against it, so the badge stays apart from the background.
    "Warning": "#9a4d00",
}

LOG_FILE_NAME = "dictation.log"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 3
# "Copy diagnostics" returns the current session: everything since the last
# line carrying this marker. The line budget is only the safety net for a very
# long session (or a log without a marker), because the text goes to the
# clipboard and has to stay pasteable.
SESSION_START_LOG_MARKER = "app_session_started"
DIAGNOSTICS_MAX_LINES = 800
# Where faulthandler writes the stacks of a crash in native code (Qt, a C
# extension), which Python logging never sees; next to the log. One previous
# file is kept: past this size it becomes `crash.log.1` at the next start.
CRASH_LOG_FILE_NAME = "crash.log"
CRASH_LOG_MAX_BYTES = 1_000_000
# How much of the previous session's native trace the next start copies into
# the log: the dump that ended the session, its start and end when it is
# longer (`logger._trace_excerpt`).
CRASH_TRACE_MAX_LINES = 300
DOC_MODELS_PATH = "docs/models.md"
DOC_SSL_PROXY_PATH = "docs/advanced-setup.md#ssl--proxy-issues"

KEYRING_SERVICE_NAME = "stt-app"
LEGACY_KEYRING_SERVICE_NAMES = ("tts-app",)

SENDINPUT_RETRY_ATTEMPTS = 3
SENDINPUT_RETRY_SLEEP_S = 0.02
CLIPBOARD_SETTLE_S = 0.02
WM_PASTE_TIMEOUT_MS = 250
# A dictation overwrites the clipboard and puts it back afterwards, so the
# capture has to copy every format the clipboard holds -- a screenshot
# (CF_DIB), a file selection (CF_HDROP), formatted text (HTML Format) --
# and not just the text. That copy runs on the Qt main thread and is paid
# once per dictation, so it needs a ceiling: past either of these the
# capture keeps CF_UNICODETEXT alone and the rest of the clipboard is left
# as the transcript replaced it. 128 MiB is far above the few megabytes a
# screenshot costs and far below what would stall the UI; the total is
# twice that because one clipboard legitimately carries the same picture in
# several formats (CF_DIB and CF_DIBV5 side by side).
CLIPBOARD_CAPTURE_MAX_FORMAT_BYTES = 128 * 1024 * 1024
CLIPBOARD_CAPTURE_MAX_TOTAL_BYTES = 256 * 1024 * 1024
# How long the transcript stays on the clipboard after a SendInput paste before
# the previous clipboard is put back. The predecessor was 160 ms *slept on the
# Qt main thread*, and that thread is what bounded it: streaming inserts run
# every ~350 ms, so a longer sleep froze the UI while the user was dictating.
# 160 ms was never enough for the case that loses a transcript. Electron and
# Chromium targets read the clipboard from their renderer process, seconds late
# under CPU load: a 326-character transcript reported as pasted 196 ms after
# the transcription finished delivered the *previous* clipboard content while
# local transcription pinned the CPU, and the user had to insert it again by
# hand 4.5 s later. The wait now runs on a throwaway timer thread, so the Qt
# thread pays nothing for it and the only cost of holding the clipboard longer
# is that the user's own Ctrl+V within this window pastes the transcript
# instead of what they copied -- and copying something themselves cancels the
# restore outright, so the window closes as soon as they need it to.
CLIPBOARD_RESTORE_DELAY_S = 1.5
# And how long that deferred restore keeps waiting for a target that still has
# not answered WM_NULL. Past this the transcript is left on the clipboard for
# good: a target this slow has demonstrably not read it yet, and restoring is
# exactly what turns its eventual paste into the user's old content.
CLIPBOARD_RESTORE_MAX_WAIT_S = 10.0
# A transcript no program has fetched from the clipboard when its restore is
# due (`clipboard_owner`: the read receipt) stays there until this long after
# the keystroke, measured like the restore delay. Only then is the clipboard
# put back and the paste reported as not inserted. Putting it back at the
# restore delay made a target that reads later than that paste the user's old
# clipboard content; waiting longer delays the report of a paste that went
# to a button, and every paste queued behind it.
PASTE_READ_RECEIPT_WAIT_S = 3.0
# A restore that fails -- another program held the clipboard for longer than
# one operation's opens, or closed our open after its `EmptyClipboard` -- is
# written again from the captured state this many times, this far apart, on
# the restore's timer thread; only then is it reported through the tray. A
# restore that found the clipboard emptied by our own write had left the user
# with nothing at all, and nothing ever tried again. Each attempt is one
# reopen-guarded operation (about 0.33 s at most), never a sleep on the Qt
# thread, and every attempt first checks that the clipboard still holds our
# transcript or our own partial restore, so it never writes over a copy the
# user made meanwhile. 3 x 1.0 s covers a clipboard manager or an RDP
# redirection holding the clipboard for a few seconds.
CLIPBOARD_RESTORE_RETRY_ATTEMPTS = 3
CLIPBOARD_RESTORE_RETRY_DELAY_S = 1.0
# Inserts are often triggered straight from a WM_HOTKEY press, so the user's
# physical Ctrl/Alt/Shift/Win keys can still be down when Ctrl+V is injected.
# The target would then see e.g. Ctrl+Alt+V (AltGr+V) instead of a paste, so
# the inserter waits for all physical modifiers to be released first.
PASTE_MODIFIER_RELEASE_TIMEOUT_S = 1.5
PASTE_MODIFIER_POLL_INTERVAL_S = 0.01
# That wait ends before the clipboard write and the settle sleep, so the keys
# are read once more right before the keystroke; a key pressed since then is
# waited for again, at most this many times (the record hotkey of the next
# dictation is one press; keys drummed beyond that cancel the paste).
PASTE_MODIFIER_RECHECK_ROUNDS = 2
# Before restoring the previous clipboard after a SendInput paste, wait until
# the target window's thread answers WM_NULL again: a busy target has not
# processed the injected Ctrl+V yet, and restoring early would make its late
# clipboard read paste the old content instead of the transcript. If the
# target stays unresponsive past this budget, the restore is skipped so the
# eventual paste still reads the transcript.
PASTE_TARGET_RESPONSIVE_TIMEOUT_S = 2.0
PASTE_TARGET_RESPONSIVE_PROBE_MS = 200
# The probe blocks for PASTE_TARGET_RESPONSIVE_PROBE_MS only while the target
# is merely busy. `SMTO_ABORTIFHUNG` makes it return *immediately* for a target
# Windows already considers hung -- which is the case this wait exists for --
# so without a sleep the loop is unthrottled. Measured on the Qt main thread:
# 953,446 probes in 1.994 s at 100% of one core, i.e. every paste into a hung
# target froze the whole app for the full budget. At 10 ms that is 200 probes,
# and the busy case pays at most one extra sleep per 200 ms probe.
PASTE_TARGET_RESPONSIVE_POLL_INTERVAL_S = 0.01
# After a paste reports success, `paste_target_check` asks on a worker thread
# whether the focused element shows a caret (report-only; never delays the
# paste). A "no caret" reading is read again after each of these delays, and
# "not a text field" stands only when every reading agrees: a reading taken
# while the target is still settling its focus must not decide on its own.
PASTE_TARGET_CHECK_RECHECK_DELAYS_S = (0.1, 0.25)
# How long the controller waits for the check before it counts as "unknown",
# which is the behaviour from before the check existed (the completion tone
# then plays late). A reading costs 0.05-50 ms on this machine, the MSAA call
# is a cross-process WM_GETOBJECT, and a hung target answers it late or never.
PASTE_TARGET_CHECK_TIMEOUT_MS = 1000
