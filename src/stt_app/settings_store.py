from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from .app_paths import settings_path, transcript_history_path
from .config import (
    CONCURRENT_TRANSCRIPTION_MODE_CANCEL,
    CONCURRENT_TRANSCRIPTION_MODE_INSERT,
    CUSTOM_API_MODES,
    DEFAULT_ALLOW_INSECURE_KEY_STORAGE,
    DEFAULT_ASSEMBLYAI_MODEL,
    DEFAULT_ASSEMBLYAI_REGION,
    DEFAULT_AZURE_ENDPOINT,
    DEFAULT_AZURE_SPEECH_MODEL,
    DEFAULT_CANCEL_HOTKEY,
    DEFAULT_COMPLETION_BEEP_ENABLED,
    DEFAULT_COMPLETION_BEEP_TONE,
    DEFAULT_CONCURRENT_TRANSCRIPTION_MODE,
    DEFAULT_CUSTOM_API_MODE,
    DEFAULT_CUSTOM_ENDPOINT,
    DEFAULT_CUSTOM_KEY_COMMAND,
    DEFAULT_CUSTOM_MODEL,
    DEFAULT_CUSTOM_VOCABULARY,
    DEFAULT_DEEPGRAM_MODEL,
    DEFAULT_DEEPGRAM_REGION,
    DEFAULT_DISPLAY_TIMEZONE,
    DEFAULT_ELEVENLABS_MODEL,
    DEFAULT_ENGINE,
    DEFAULT_FUNASR_MODEL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GROQ_MODEL,
    DEFAULT_HISTORY_MAX_ITEMS,
    DEFAULT_HOTKEY,
    DEFAULT_IMMEDIATE_BACKGROUND_INSERT,
    DEFAULT_INPUT_DEVICE_NAME,
    DEFAULT_INSERT_TARGET,
    DEFAULT_KEEP_MICROPHONE_WARM,
    DEFAULT_KEEP_ONNX_MODEL_LOADED,
    DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD,
    DEFAULT_LANGUAGE_MODE,
    DEFAULT_LOCAL_ONNX_DEVICE,
    DEFAULT_META_MODEL,
    DEFAULT_MISTRAL_MODEL,
    DEFAULT_MODE,
    DEFAULT_MODEL_DIR,
    DEFAULT_MODEL_SIZE,
    DEFAULT_MODEL_SPEECH_DETECTION_ENABLED,
    DEFAULT_OFFLINE_MODE,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_OPENROUTER_MODEL,
    DEFAULT_OVERLAY_ALWAYS_ON_TOP,
    DEFAULT_OVERLAY_CORNER,
    DEFAULT_OVERLAY_OPACITY_PERCENT,
    DEFAULT_PASTE_MODE,
    DEFAULT_RECORDINGS_DIR,
    DEFAULT_RECORDINGS_MAX_COUNT,
    DEFAULT_REPASTE_HOTKEY,
    DEFAULT_SAVE_ALL_RECORDINGS,
    DEFAULT_SAVE_LAST_WAV,
    DEFAULT_SHOW_OVERLAY_HOTKEY,
    DEFAULT_SILENCE_GATE_ENABLED,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    DEFAULT_SONIOX_MODEL,
    DEFAULT_SONIOX_REGION,
    DEFAULT_SPEECHMATICS_MODEL,
    DEFAULT_SPEECHMATICS_REGION,
    DEFAULT_START_BEEP_ENABLED,
    DEFAULT_START_BEEP_TONE,
    DEFAULT_TRAY_MIDDLE_CLICK_TOGGLE,
    DEFAULT_VAD_ENABLED,
    DEFAULT_VAD_ENERGY_THRESHOLD,
    DEVICE_AWARE_LOCAL_MODELS,
    ENGINE_LABELS,
    FASTER_WHISPER_MODEL_SIZES,
    HISTORY_MAX_ITEMS_MAX,
    LOCAL_WEBGPU_DEVICE_POLICIES,
    ONNX_MEASURABLE_DEVICES,
    OVERLAY_OPACITY_MAX_PERCENT,
    OVERLAY_OPACITY_MIN_PERCENT,
    RECORDINGS_MAX_COUNT_CEILING,
    RECORDINGS_MAX_COUNT_UNLIMITED,
    REMOTE_MODEL_LIST_ENGINES,
    REMOTE_MODEL_ROSTERS,
    RETIRED_LOCAL_MODEL_SUCCESSORS,
    RETIRED_REMOTE_MODELS,
    SCHEMA_VERSION,
    SILENCE_GATE_THRESHOLD_MAX,
    SILENCE_GATE_THRESHOLD_MIN,
    SPEECHMATICS_MELIA_MODEL,
    VAD_ENERGY_THRESHOLD_MAX,
    VAD_ENERGY_THRESHOLD_MIN,
    VALID_CONCURRENT_TRANSCRIPTION_MODES,
    VALID_DISPLAY_TIMEZONES,
    VALID_ENGINES,
    VALID_INSERT_TARGETS,
    VALID_LANGUAGE_MODES,
    VALID_MODEL_SIZES,
    VALID_MODES,
    VALID_OVERLAY_CORNERS,
    VALID_PASTE_MODES,
    VALID_START_BEEP_TONES,
    effective_preferred_device,
    normalize_assemblyai_region,
    normalize_deepgram_region,
    normalize_soniox_region,
    normalize_speechmatics_region,
    onnx_auto_device_order,
    order_with_preferred_device,
    remote_model_choice,
    retired_remote_successor,
)
from .hotkey import parse_hotkey
from .persistence import (
    SOURCE_BACKUP_PRIMARY_UNREADABLE,
    SOURCE_UNREADABLE,
    atomic_write_json,
    backup_path,
    load_json_with_backup,
    lock_for_path,
    note_unreadable_store,
    parse_json_bool,
    publish_after_retiring_backup,
    quarantine_corrupt_file,
    refuse_to_overwrite_unreadable,
    store_unavailable_error,
)
from .secret_store import ENDPOINT_KEY_PROVIDERS, credential_endpoint_digest
from .transcript_history import TranscriptHistoryStore

_LOGGER = logging.getLogger(__name__)

logger = logging.getLogger(__name__)

CURRENT_SCHEMA_VERSION = SCHEMA_VERSION
_UNAVAILABLE_LEGACY_KEY_ROUTE = "unavailable"
_HISTORY_RETENTION_SCHEMA_VERSION = 16
_SILENCE_GATE_DEFAULT_SCHEMA_VERSION = 22
_LEGACY_DEFAULT_HISTORY_MAX_ITEMS = 20

DEFAULTS = {
    "schema_version": CURRENT_SCHEMA_VERSION,
    "hotkey": DEFAULT_HOTKEY,
    "cancel_hotkey": DEFAULT_CANCEL_HOTKEY,
    "show_overlay_hotkey": DEFAULT_SHOW_OVERLAY_HOTKEY,
    "repaste_hotkey": DEFAULT_REPASTE_HOTKEY,
    "model_size": DEFAULT_MODEL_SIZE,
    "language_mode": DEFAULT_LANGUAGE_MODE,
    "custom_vocabulary": DEFAULT_CUSTOM_VOCABULARY,
    "personal_corrections": "",
    "vad_enabled": DEFAULT_VAD_ENABLED,
    "model_speech_detection_enabled": DEFAULT_MODEL_SPEECH_DETECTION_ENABLED,
    "input_device_name": DEFAULT_INPUT_DEVICE_NAME,
    "keep_microphone_warm": DEFAULT_KEEP_MICROPHONE_WARM,
    "silence_gate_enabled": DEFAULT_SILENCE_GATE_ENABLED,
    "silence_gate_threshold": DEFAULT_SILENCE_GATE_THRESHOLD,
    "vad_energy_threshold": DEFAULT_VAD_ENERGY_THRESHOLD,
    "save_last_wav": DEFAULT_SAVE_LAST_WAV,
    "save_all_recordings": DEFAULT_SAVE_ALL_RECORDINGS,
    "recordings_dir": DEFAULT_RECORDINGS_DIR,
    "recordings_max_count": DEFAULT_RECORDINGS_MAX_COUNT,
    "history_max_items": DEFAULT_HISTORY_MAX_ITEMS,
    "display_timezone": DEFAULT_DISPLAY_TIMEZONE,
    "overlay_opacity_percent": DEFAULT_OVERLAY_OPACITY_PERCENT,
    "overlay_always_on_top": DEFAULT_OVERLAY_ALWAYS_ON_TOP,
    "engine": DEFAULT_ENGINE,
    "mode": DEFAULT_MODE,
    "pending_model_moves": [],
    "concurrent_transcription_mode": DEFAULT_CONCURRENT_TRANSCRIPTION_MODE,
    "immediate_background_insert": DEFAULT_IMMEDIATE_BACKGROUND_INSERT,
    "insert_target": DEFAULT_INSERT_TARGET,
    "paste_mode": DEFAULT_PASTE_MODE,
    "keep_transcript_in_clipboard": DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD,
    "allow_insecure_key_storage": DEFAULT_ALLOW_INSECURE_KEY_STORAGE,
    "offline_mode": DEFAULT_OFFLINE_MODE,
    "keep_onnx_model_loaded": DEFAULT_KEEP_ONNX_MODEL_LOADED,
    "local_onnx_device": DEFAULT_LOCAL_ONNX_DEVICE,
    "onnx_auto_preferred_devices": {},
    "start_beep_enabled": DEFAULT_START_BEEP_ENABLED,
    "start_beep_tone": DEFAULT_START_BEEP_TONE,
    "completion_beep_enabled": DEFAULT_COMPLETION_BEEP_ENABLED,
    "completion_beep_tone": DEFAULT_COMPLETION_BEEP_TONE,
    "tray_middle_click_toggle": DEFAULT_TRAY_MIDDLE_CLICK_TOGGLE,
    "overlay_corner": DEFAULT_OVERLAY_CORNER,
    "model_dir": DEFAULT_MODEL_DIR,
    "has_openai_key": False,
    "has_deepgram_key": False,
    "has_assemblyai_key": False,
    "has_groq_key": False,
    "has_elevenlabs_key": False,
    "has_azure_key": False,
    "has_funasr_key": False,
    "has_custom_key": False,
    "has_speechmatics_key": False,
    "has_mistral_key": False,
    "has_meta_key": False,
    "has_openrouter_key": False,
    "has_soniox_key": False,
    "has_gemini_key": False,
    "groq_model": DEFAULT_GROQ_MODEL,
    "openai_model": DEFAULT_OPENAI_MODEL,
    "deepgram_model": DEFAULT_DEEPGRAM_MODEL,
    "assemblyai_model": DEFAULT_ASSEMBLYAI_MODEL,
    "elevenlabs_model": DEFAULT_ELEVENLABS_MODEL,
    "azure_speech_model": DEFAULT_AZURE_SPEECH_MODEL,
    "azure_endpoint": DEFAULT_AZURE_ENDPOINT,
    "funasr_model": DEFAULT_FUNASR_MODEL,
    "custom_endpoint": DEFAULT_CUSTOM_ENDPOINT,
    "custom_model": DEFAULT_CUSTOM_MODEL,
    "custom_api_mode": DEFAULT_CUSTOM_API_MODE,
    "custom_key_command": DEFAULT_CUSTOM_KEY_COMMAND,
    "custom_models": (),
    "custom_models_endpoint": "",
    "assemblyai_region": DEFAULT_ASSEMBLYAI_REGION,
    "deepgram_region": DEFAULT_DEEPGRAM_REGION,
    "speechmatics_model": DEFAULT_SPEECHMATICS_MODEL,
    "speechmatics_region": DEFAULT_SPEECHMATICS_REGION,
    "mistral_model": DEFAULT_MISTRAL_MODEL,
    "meta_model": DEFAULT_META_MODEL,
    "openrouter_model": DEFAULT_OPENROUTER_MODEL,
    "openrouter_models": (),
    "soniox_model": DEFAULT_SONIOX_MODEL,
    "soniox_region": DEFAULT_SONIOX_REGION,
    "gemini_model": DEFAULT_GEMINI_MODEL,
    "discovered_models": {},
}


def _int_or_none(value: Any) -> int | None:
    # `OverflowError` is an `ArithmeticError`, not a `ValueError`, so naming
    # only the usual two let it escape `from_dict` -- and because the file
    # *parsed*, the store returned it as the primary payload and the crash
    # happened afterwards, so the backup was never read and the primary was
    # never quarantined. `main` calls `load()` before any window exists, so a
    # packaged build became a double-click that does nothing. Both directions
    # reach it: `int(float("inf"))` from JSON's non-standard `Infinity` or
    # from `1e400`, and `float(<400-digit integer>)` in the two float fields.
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _text_setting(value: Any) -> str:
    """A free-text setting, stripped; anything that is not a string is "".

    `str()` of a hand-edited `null` or list would store the word None or a
    Python repr as an endpoint or a command line.
    """
    return value.strip() if isinstance(value, str) else ""


def retired_model_moves(raw: dict[str, Any]) -> list[dict[str, str]]:
    """The retired models a saved choice moves away from, local ones first.

    One `{"engine", "from", "to", "extra"}` per move; `extra` is a sentence the
    notice appends. Only for an engine the user uses: the selected one, or one
    with a stored key. A file written before the engine existed carries its
    default for everyone (`openai_model` once did), and telling a user about a
    provider they never set up is noise. Reads the file's own values, before
    `AppSettings.from_dict` replaces them.
    """
    moves: list[dict[str, str]] = []
    selected = str(raw.get("engine", DEFAULT_ENGINE)).strip().lower()
    local_model = raw.get("model_size")
    local_old = local_model.strip().lower() if isinstance(local_model, str) else ""
    local_successor = RETIRED_LOCAL_MODEL_SUCCESSORS.get(local_old)
    if local_successor is not None and selected == DEFAULT_ENGINE:
        # The local roster uses the same notice as the remote ones. A remote
        # engine never reads `model_size`, so there it moves without a word.
        # A saved Streaming choice that lands on a Whisper size (none of which
        # streams since 2026-12-07) moves to Batch in `AppSettings.from_dict`,
        # whose mode move follows this one in the same notice.
        moves.append(
            {
                "engine": DEFAULT_ENGINE,
                "from": local_old,
                "to": local_successor,
                "extra": "",
            }
        )
    for engine in RETIRED_REMOTE_MODELS:
        stored = raw.get(_REMOTE_MODEL_FIELDS[engine])
        successor = retired_remote_successor(engine, stored)
        if not successor:
            continue
        if selected != engine and not parse_json_bool(raw.get(f"has_{engine}_key")):
            continue
        extra = ""
        vocabulary = raw.get("custom_vocabulary")
        if (
            engine == "speechmatics"
            and successor == SPEECHMATICS_MELIA_MODEL
            and isinstance(vocabulary, str)
            and vocabulary.strip()
        ):
            # Melia 1 has no custom dictionary; the move stays on Melia 1
            # because Enhanced costs three times as much (nothing is raised
            # without the user's say), so the notice names the difference.
            extra = (
                "Melia 1 does not use your custom vocabulary; "
                "Speechmatics Enhanced does (pick it in Settings)."
            )
        moves.append(
            {
                "engine": engine,
                "from": str(stored).strip(),
                "to": successor,
                "extra": extra,
            }
        )
    return moves


def remote_move_line(move: dict[str, str]) -> str:
    """The notice line of one remote move (the local line is built where the
    model names and the disk are known: `settings_dialog_helpers`)."""
    line = (
        f"{ENGINE_LABELS[move['engine']]}: {move['from']} is no longer offered, "
        f"your choice is now {move['to']}."
    )
    return f"{line} {move['extra']}" if move.get("extra") else line


# Settings this app had and removed, so a file that still holds one is not
# carried as a newer build's key but dropped by the load's own rewrite
# (`SettingsStore.load`). `streaming_full_final_transcript` re-transcribed a
# Whisper stream at its end and went with Whisper streaming (2026-12-07).
_REMOVED_SETTING_KEYS = frozenset({"streaming_full_final_transcript"})

_MOVE_KEYS = ("engine", "from", "to", "extra")
# The one move that changes a mode rather than a model: a saved Streaming
# choice with a Whisper model, which no longer streams (2026-12-07). It waits
# in `pending_model_moves` like a model move; `kind` tells the notice apart.
STREAMING_TO_BATCH_MOVE: dict[str, str] = {
    "engine": DEFAULT_ENGINE,
    "from": "streaming",
    "to": "batch",
    "extra": "",
    "kind": "mode",
}


def is_mode_move(move: dict[str, str]) -> bool:
    return move.get("kind") == "mode"


def _pending_model_moves(
    raw: dict[str, Any], mode_moves: list[dict[str, str]]
) -> list[dict[str, str]]:
    """The moves still waiting to be announced: those the file already holds
    (an earlier start moved them and was closed before the tray showed them)
    followed by the model moves and then the mode move this load made. Damage
    is dropped, repeats merged."""
    return _valid_moves([*_stored_moves(raw), *retired_model_moves(raw), *mode_moves])


def _stored_moves(raw: dict[str, Any]) -> list[Any]:
    stored = raw.get("pending_model_moves")
    return list(stored) if isinstance(stored, list) else []


def _final_successor(engine: str, model: str) -> str:
    """The model a pending move lands on once every later retirement is applied.

    A move recorded before its target was itself retired (an unannounced
    `tiny -> small` from before `small` left on 2026-12-07) would otherwise
    announce a model the app no longer offers, with "Downloading it now" for a
    download that never starts. Bounded by a seen set, so a cycle in the
    tables cannot loop.
    """
    table = (
        RETIRED_LOCAL_MODEL_SUCCESSORS
        if engine == DEFAULT_ENGINE
        else RETIRED_REMOTE_MODELS.get(engine, {})
    )
    seen = {model}
    while model in table and table[model] not in seen:
        model = table[model]
        seen.add(model)
    return model


def _valid_moves(candidates: list[Any]) -> list[dict[str, str]]:
    moves: list[dict[str, str]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        move = {
            key: candidate.get(key, "")
            for key in _MOVE_KEYS
            if isinstance(candidate.get(key, ""), str)
        }
        if len(move) != len(_MOVE_KEYS) or not (
            move["engine"] and move["from"] and move["to"]
        ):
            continue
        if is_mode_move(candidate):
            move["kind"] = "mode"
        else:
            move["to"] = _final_successor(move["engine"], move["to"])
        if not any(
            (m["engine"], m["from"], m["to"])
            == (move["engine"], move["from"], move["to"])
            for m in moves
        ):
            moves.append(move)
    return moves


def _exact_int_or_none(value: Any) -> int | None:
    """`_int_or_none`, but a value that is not exactly an integer is refused.

    `int()` truncates toward zero and accepts a bool, so `-0.5`, `0.9` and
    `False` all became 0 -- and for `recordings_max_count` 0 is "keep every
    recording", the one value the negative branch in `from_dict` exists to
    keep unreachable by accident. Truncating a count is wrong in either
    direction anyway: nothing in the app writes a fraction there, so a stored
    one is damage, and reading damage as a deliberate retention setting is
    what this refuses. `True` is refused with `False`: `int(True)` is a legal
    count of 1, which would make a boolean in the file look like a setting
    the user chose. `history_max_items` reads through it for the same
    reason, and there the boolean was the destructive value: a limit of 1
    deletes every transcript but the newest at the next dictation.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and not value.is_integer():
        # `is_integer()` answers False for NaN and for either infinity rather
        # than raising, so this one test covers the non-finite cases as well.
        return None
    return _int_or_none(value)


def _parse_history_limit(value: Any, schema_version: int) -> int | None:
    limit = _exact_int_or_none(value)
    if limit is None:
        return None
    if (
        schema_version < _HISTORY_RETENTION_SCHEMA_VERSION
        and limit == _LEGACY_DEFAULT_HISTORY_MAX_ITEMS
    ):
        return DEFAULT_HISTORY_MAX_ITEMS
    return max(0, min(HISTORY_MAX_ITEMS_MAX, limit))


@dataclass(slots=True)
class AppSettings:
    schema_version: int = CURRENT_SCHEMA_VERSION
    hotkey: str = DEFAULT_HOTKEY
    cancel_hotkey: str = DEFAULT_CANCEL_HOTKEY
    show_overlay_hotkey: str = DEFAULT_SHOW_OVERLAY_HOTKEY
    repaste_hotkey: str = DEFAULT_REPASTE_HOTKEY
    model_size: str = DEFAULT_MODEL_SIZE
    language_mode: str = DEFAULT_LANGUAGE_MODE
    custom_vocabulary: str = DEFAULT_CUSTOM_VOCABULARY
    personal_corrections: str = ""
    vad_enabled: bool = DEFAULT_VAD_ENABLED
    model_speech_detection_enabled: bool = DEFAULT_MODEL_SPEECH_DETECTION_ENABLED
    input_device_name: str = DEFAULT_INPUT_DEVICE_NAME
    keep_microphone_warm: bool = DEFAULT_KEEP_MICROPHONE_WARM
    silence_gate_enabled: bool = DEFAULT_SILENCE_GATE_ENABLED
    silence_gate_threshold: float = DEFAULT_SILENCE_GATE_THRESHOLD
    vad_energy_threshold: float = DEFAULT_VAD_ENERGY_THRESHOLD
    save_last_wav: bool = DEFAULT_SAVE_LAST_WAV
    save_all_recordings: bool = DEFAULT_SAVE_ALL_RECORDINGS
    recordings_dir: str = DEFAULT_RECORDINGS_DIR
    recordings_max_count: int = DEFAULT_RECORDINGS_MAX_COUNT
    history_max_items: int = DEFAULT_HISTORY_MAX_ITEMS
    display_timezone: str = DEFAULT_DISPLAY_TIMEZONE
    overlay_opacity_percent: int = DEFAULT_OVERLAY_OPACITY_PERCENT
    overlay_always_on_top: bool = DEFAULT_OVERLAY_ALWAYS_ON_TOP
    engine: str = DEFAULT_ENGINE
    mode: str = DEFAULT_MODE
    # Retired-model moves not yet announced in the tray (`retired_model_moves`),
    # kept in the file until the tray has shown them, so a start that is closed
    # before the balloon appears still tells the user at the next one.
    pending_model_moves: list[dict[str, str]] = field(default_factory=list)
    concurrent_transcription_mode: str = DEFAULT_CONCURRENT_TRANSCRIPTION_MODE
    immediate_background_insert: bool = DEFAULT_IMMEDIATE_BACKGROUND_INSERT
    insert_target: str = DEFAULT_INSERT_TARGET
    paste_mode: str = DEFAULT_PASTE_MODE
    keep_transcript_in_clipboard: bool = DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD
    allow_insecure_key_storage: bool = DEFAULT_ALLOW_INSECURE_KEY_STORAGE
    offline_mode: bool = DEFAULT_OFFLINE_MODE
    keep_onnx_model_loaded: bool = DEFAULT_KEEP_ONNX_MODEL_LOADED
    local_onnx_device: str = DEFAULT_LOCAL_ONNX_DEVICE
    # Model name -> the device a finished benchmark measured as fastest for it,
    # which is the device the `auto` policy then starts with. Never mutated in
    # place: `dataclasses.replace` copies the reference, so every snapshot that
    # still holds this object -- the dialog's populated baseline among them --
    # would see the change. Build a new dict and `replace` instead.
    onnx_auto_preferred_devices: dict[str, str] = field(default_factory=dict)
    start_beep_enabled: bool = DEFAULT_START_BEEP_ENABLED
    start_beep_tone: str = DEFAULT_START_BEEP_TONE
    completion_beep_enabled: bool = DEFAULT_COMPLETION_BEEP_ENABLED
    completion_beep_tone: str = DEFAULT_COMPLETION_BEEP_TONE
    tray_middle_click_toggle: bool = DEFAULT_TRAY_MIDDLE_CLICK_TOGGLE
    overlay_corner: str = DEFAULT_OVERLAY_CORNER
    model_dir: str = DEFAULT_MODEL_DIR
    has_openai_key: bool = False
    has_deepgram_key: bool = False
    has_assemblyai_key: bool = False
    has_groq_key: bool = False
    has_elevenlabs_key: bool = False
    has_azure_key: bool = False
    has_funasr_key: bool = False
    has_custom_key: bool = False
    has_speechmatics_key: bool = False
    has_mistral_key: bool = False
    has_meta_key: bool = False
    has_openrouter_key: bool = False
    has_soniox_key: bool = False
    has_gemini_key: bool = False
    groq_model: str = DEFAULT_GROQ_MODEL
    openai_model: str = DEFAULT_OPENAI_MODEL
    deepgram_model: str = DEFAULT_DEEPGRAM_MODEL
    assemblyai_model: str = DEFAULT_ASSEMBLYAI_MODEL
    elevenlabs_model: str = DEFAULT_ELEVENLABS_MODEL
    azure_speech_model: str = DEFAULT_AZURE_SPEECH_MODEL
    azure_endpoint: str = DEFAULT_AZURE_ENDPOINT
    funasr_model: str = DEFAULT_FUNASR_MODEL
    # A bring-your-own OpenAI-compatible endpoint. The model is free text:
    # the endpoint decides what it offers, so nothing is checked against a
    # list. The key command, when set, prints a short-lived token and wins
    # over a stored key; it is a command line, not a secret.
    custom_endpoint: str = DEFAULT_CUSTOM_ENDPOINT
    # Pin raw credentials to the route saved before its first change. An
    # empty value denotes an unmodified configuration from before binding.
    azure_legacy_key_digest: str = ""
    custom_legacy_key_digest: str = ""
    custom_model: str = DEFAULT_CUSTOM_MODEL
    custom_api_mode: str = DEFAULT_CUSTOM_API_MODE
    custom_key_command: str = DEFAULT_CUSTOM_KEY_COMMAND
    # The model ids the endpoint listed at the last Refresh on the
    # Transcription tab, so the model combo offers them again after a
    # restart. A cache of the endpoint's answer, not a list the chosen model
    # is checked against. No schema bump: an absent key is the empty list.
    custom_models: tuple[str, ...] = ()
    # The base URL `custom_models` was listed by. A list is offered only
    # while it matches `custom_endpoint` (`listed_custom_models`): Save API
    # Keys writes a new URL without the list, and another endpoint's models
    # must not pass for this one's.
    custom_models_endpoint: str = ""
    # Data residency: "us" is the vendor's default endpoint (what every
    # build before these fields sent), "eu" its EU host. No schema bump:
    # an absent key is the default, and an older build keeps an unknown
    # key through `SettingsStore._unknown_keys`.
    assemblyai_region: str = DEFAULT_ASSEMBLYAI_REGION
    deepgram_region: str = DEFAULT_DEEPGRAM_REGION
    # Speechmatics names its regions itself (eu1, us1, au1), so its region
    # is a field of its own rather than the us/eu pair above. Added on
    # 2026-10-01, likewise without a schema bump.
    speechmatics_model: str = DEFAULT_SPEECHMATICS_MODEL
    speechmatics_region: str = DEFAULT_SPEECHMATICS_REGION
    mistral_model: str = DEFAULT_MISTRAL_MODEL
    meta_model: str = DEFAULT_META_MODEL
    # OpenRouter's model is free text like the custom endpoint's, with the
    # list its last Refresh returned (same cache rules as `custom_models`;
    # the URL is fixed, so no URL is stored beside it).
    openrouter_model: str = DEFAULT_OPENROUTER_MODEL
    openrouter_models: tuple[str, ...] = ()
    # Soniox's batch model (the realtime model is fixed) and its project
    # region: us, eu, jp or in. Added 2026-11-26 without a schema bump.
    soniox_model: str = DEFAULT_SONIOX_MODEL
    soniox_region: str = DEFAULT_SONIOX_REGION
    # Google Gemini's model (added 2026-12-08 without a schema bump).
    gemini_model: str = DEFAULT_GEMINI_MODEL
    # What the last Refresh listed per engine of
    # `config.REMOTE_MODEL_LIST_ENGINES`, kept like `openrouter_models`:
    # written only by a Refresh that returned models, offered in the picker,
    # never selected on its own. Added 2026-12-07 without a schema bump.
    discovered_models: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AppSettings:
        merged: dict[str, Any] = dict(DEFAULTS)
        merged.update(raw)
        personal_corrections = merged["personal_corrections"]
        raw_schema_version = _int_or_none(raw.get("schema_version")) or 0

        language_mode = str(merged.get("language_mode", DEFAULT_LANGUAGE_MODE)).lower()
        if language_mode not in VALID_LANGUAGE_MODES:
            language_mode = DEFAULT_LANGUAGE_MODE

        engine = str(merged.get("engine", DEFAULT_ENGINE)).lower()
        if engine not in VALID_ENGINES:
            engine = DEFAULT_ENGINE

        mode = str(merged.get("mode", DEFAULT_MODE)).lower()
        if mode not in VALID_MODES:
            mode = DEFAULT_MODE

        paste_mode = str(merged.get("paste_mode", DEFAULT_PASTE_MODE)).lower()
        if paste_mode not in VALID_PASTE_MODES:
            paste_mode = DEFAULT_PASTE_MODE

        try:
            silence_gate_threshold = float(
                merged.get(
                    "silence_gate_threshold",
                    DEFAULT_SILENCE_GATE_THRESHOLD,
                )
            )
        except (TypeError, ValueError, OverflowError):
            silence_gate_threshold = DEFAULT_SILENCE_GATE_THRESHOLD
        if not math.isfinite(silence_gate_threshold):
            # A NaN survives `float()` and then defeats the clamp: every
            # comparison against it is False, so `max`/`min` return whichever
            # bound they were handed first and the setting silently becomes a
            # boundary value rather than the default.
            silence_gate_threshold = DEFAULT_SILENCE_GATE_THRESHOLD
        silence_gate_threshold = min(
            SILENCE_GATE_THRESHOLD_MAX,
            max(SILENCE_GATE_THRESHOLD_MIN, silence_gate_threshold),
        )

        insert_target = (
            str(merged.get("insert_target", DEFAULT_INSERT_TARGET)).strip().lower()
        )
        if insert_target not in VALID_INSERT_TARGETS:
            insert_target = DEFAULT_INSERT_TARGET

        # Read from raw (not merged) so an absent key can fall back to the
        # earlier boolean before defaulting.
        concurrent_transcription_mode = (
            str(raw.get("concurrent_transcription_mode", "")).strip().lower()
        )
        if concurrent_transcription_mode not in VALID_CONCURRENT_TRANSCRIPTION_MODES:
            # Migrate the earlier boolean: True meant "queue + insert", while
            # False meant the old discard-on-supersede behavior, now "cancel".
            legacy_queue = raw.get("transcription_queue_enabled")
            if legacy_queue is not None:
                concurrent_transcription_mode = (
                    CONCURRENT_TRANSCRIPTION_MODE_INSERT
                    if bool(legacy_queue)
                    else CONCURRENT_TRANSCRIPTION_MODE_CANCEL
                )
            else:
                concurrent_transcription_mode = DEFAULT_CONCURRENT_TRANSCRIPTION_MODE

        model_size = str(merged.get("model_size", DEFAULT_MODEL_SIZE)).strip().lower()
        successor = RETIRED_LOCAL_MODEL_SUCCESSORS.get(model_size)
        if successor is not None:
            # A model this version retired on purpose
            # (`config.RETIRED_LOCAL_MODEL_SUCCESSORS`): the selection moves to
            # its successor here, `SettingsStore.load` saves it, and
            # `retired_model_moves` records it in `pending_model_moves`, which the tray
            # notice reads and clears. Only
            # a model the app retired moves; a model that is merely not
            # downloaded stays selected (the selected local model is strict).
            logger.warning(
                "Stored model '%s' was retired; using '%s'.", model_size, successor
            )
            model_size = successor
        elif model_size not in VALID_MODEL_SIZES:
            # A model this build no longer offers -- a typo, or one that was
            # retired between versions (Granite 4.1 Plus/NAR on 2026-08-26).
            # The substitution used to be completely silent, so a user whose
            # selection disappeared had no way to find out what happened.
            if model_size:
                logger.warning(
                    "Stored model '%s' is not offered by this version; "
                    "falling back to '%s'. Pick a model in Settings to make "
                    "the choice explicit again.",
                    model_size,
                    DEFAULT_MODEL_SIZE,
                )
            model_size = DEFAULT_MODEL_SIZE

        mode_moves: list[dict[str, str]] = []
        if (
            engine == DEFAULT_ENGINE
            and mode == "streaming"
            and model_size in FASTER_WHISPER_MODEL_SIZES
        ):
            # Whisper's rolling-window streaming was removed (2026-12-07). The
            # saved choice keeps its model and moves to Batch once, announced
            # with the model moves (`model_move_notices`); `SettingsStore.load`
            # saves it. A remote engine's mode is left alone: it never reads
            # `model_size`, and its own refusal names what streams.
            logger.warning(
                "Stored Streaming mode with Whisper model '%s' moved to Batch: "
                "Whisper models no longer stream.",
                model_size,
            )
            mode = "batch"
            mode_moves.append(dict(STREAMING_TO_BATCH_MOVE))

        hotkey = str(merged.get("hotkey", DEFAULT_HOTKEY))
        hotkey = _normalize_hotkey(hotkey, default=DEFAULT_HOTKEY)
        cancel_hotkey = str(merged.get("cancel_hotkey", DEFAULT_CANCEL_HOTKEY))
        cancel_hotkey = _normalize_hotkey(cancel_hotkey, default=DEFAULT_CANCEL_HOTKEY)
        # Optional hotkeys: an empty stored value is a deliberate "disabled"
        # and must stay empty; only invalid non-empty values fall back to the
        # respective default.
        show_overlay_hotkey = _normalize_optional_hotkey(
            str(merged.get("show_overlay_hotkey", DEFAULT_SHOW_OVERLAY_HOTKEY)),
            default=DEFAULT_SHOW_OVERLAY_HOTKEY,
        )
        if raw_schema_version < 21 and not show_overlay_hotkey:
            # Schema 20 briefly stored "" for "never configured"; the hotkey
            # now defaults on, so only schema >= 21 empties mean "disabled".
            show_overlay_hotkey = DEFAULT_SHOW_OVERLAY_HOTKEY
        repaste_hotkey = _normalize_optional_hotkey(
            str(merged.get("repaste_hotkey", DEFAULT_REPASTE_HOTKEY)),
            default=DEFAULT_REPASTE_HOTKEY,
        )

        # A retired id moves, damage falls to the default, and any other id is
        # the user's (typed by hand or picked from a model list) and is kept
        # exactly as written (`config.remote_model_choice`).
        remote_models = {
            engine: remote_model_choice(
                engine, merged.get(_REMOTE_MODEL_FIELDS[engine])
            )
            for engine in REMOTE_MODEL_ROSTERS
        }
        azure_endpoint = str(
            merged.get("azure_endpoint", DEFAULT_AZURE_ENDPOINT)
        ).strip()
        # Free text: a blank is no choice, anything else is the user's.
        openrouter_model = (
            _text_setting(merged.get("openrouter_model")) or DEFAULT_OPENROUTER_MODEL
        )
        custom_api_mode = (
            str(merged.get("custom_api_mode", DEFAULT_CUSTOM_API_MODE)).strip().lower()
        )
        if custom_api_mode not in CUSTOM_API_MODES:
            custom_api_mode = DEFAULT_CUSTOM_API_MODE
        start_beep_tone = (
            str(merged.get("start_beep_tone", DEFAULT_START_BEEP_TONE)).strip().lower()
        )
        if start_beep_tone not in VALID_START_BEEP_TONES:
            start_beep_tone = DEFAULT_START_BEEP_TONE
        completion_beep_tone = (
            str(merged.get("completion_beep_tone", DEFAULT_COMPLETION_BEEP_TONE))
            .strip()
            .lower()
        )
        if completion_beep_tone not in VALID_START_BEEP_TONES:
            completion_beep_tone = DEFAULT_COMPLETION_BEEP_TONE
        overlay_corner = (
            str(merged.get("overlay_corner", DEFAULT_OVERLAY_CORNER)).strip().lower()
        )
        if overlay_corner not in VALID_OVERLAY_CORNERS:
            overlay_corner = DEFAULT_OVERLAY_CORNER
        # `_exact_int_or_none`, not `int()`: truncation toward zero turned
        # `-0.5`, `0.9` and `False` into 0, which is this field's "keep every
        # recording" -- the negative branch below refuses a negative count for
        # exactly that reason and was walked around by anything that truncated
        # to zero first.
        recordings_max_count = _exact_int_or_none(
            merged.get("recordings_max_count", DEFAULT_RECORDINGS_MAX_COUNT)
        )
        if recordings_max_count is None:
            recordings_max_count = DEFAULT_RECORDINGS_MAX_COUNT
        # 0 is "keep every recording". No schema bump is needed for it: every
        # earlier version clamped this field to >= 1 when reading it and the
        # spin box could not go below 1, so a stored 0
        # cannot come from an older app. A negative value is garbage rather
        # than a stronger "unlimited" -- reading it that way would switch
        # pruning off silently -- so it lands on the default like every other
        # unusable value here.
        if recordings_max_count < RECORDINGS_MAX_COUNT_UNLIMITED:
            recordings_max_count = DEFAULT_RECORDINGS_MAX_COUNT
        recordings_max_count = min(RECORDINGS_MAX_COUNT_CEILING, recordings_max_count)
        history_max_items = _parse_history_limit(
            merged.get("history_max_items"), raw_schema_version
        )
        if history_max_items is None:
            history_max_items = DEFAULT_HISTORY_MAX_ITEMS
        silence_gate_enabled = parse_json_bool(
            merged.get("silence_gate_enabled", DEFAULT_SILENCE_GATE_ENABLED),
            default=DEFAULT_SILENCE_GATE_ENABLED,
        )
        if (
            raw_schema_version < _SILENCE_GATE_DEFAULT_SCHEMA_VERSION
            and not silence_gate_enabled
        ):
            # Older files stored the previous default (off) for everyone, so a
            # stored "off" cannot be told apart from a deliberate choice. The
            # gate is the only hallucination guard that covers every engine —
            # without it a silent recording is transcribed into invented text —
            # so adopt the new default once. A deliberate "off" saved from now
            # on carries the current schema and is kept.
            silence_gate_enabled = DEFAULT_SILENCE_GATE_ENABLED

        display_timezone = (
            str(merged.get("display_timezone", DEFAULT_DISPLAY_TIMEZONE))
            .strip()
            .lower()
        )
        if display_timezone not in VALID_DISPLAY_TIMEZONES:
            display_timezone = DEFAULT_DISPLAY_TIMEZONE
        try:
            overlay_opacity_percent = int(
                merged.get(
                    "overlay_opacity_percent",
                    DEFAULT_OVERLAY_OPACITY_PERCENT,
                )
            )
        except (TypeError, ValueError, OverflowError):
            overlay_opacity_percent = DEFAULT_OVERLAY_OPACITY_PERCENT
        overlay_opacity_percent = max(
            OVERLAY_OPACITY_MIN_PERCENT,
            min(OVERLAY_OPACITY_MAX_PERCENT, overlay_opacity_percent),
        )
        try:
            vad_energy_threshold = float(
                merged.get("vad_energy_threshold", DEFAULT_VAD_ENERGY_THRESHOLD)
            )
        except (TypeError, ValueError, OverflowError):
            vad_energy_threshold = DEFAULT_VAD_ENERGY_THRESHOLD
        if not math.isfinite(vad_energy_threshold):
            vad_energy_threshold = DEFAULT_VAD_ENERGY_THRESHOLD
        vad_energy_threshold = max(
            VAD_ENERGY_THRESHOLD_MIN,
            min(VAD_ENERGY_THRESHOLD_MAX, vad_energy_threshold),
        )

        vad_enabled = parse_json_bool(
            merged["vad_enabled"], default=DEFAULT_VAD_ENABLED
        )
        model_speech_detection_enabled = parse_json_bool(
            merged["model_speech_detection_enabled"],
            default=DEFAULT_MODEL_SPEECH_DETECTION_ENABLED,
        )
        # Older files used auto-stop to control both behaviors.
        if "vad_enabled" in raw and "model_speech_detection_enabled" not in raw:
            model_speech_detection_enabled = vad_enabled

        return cls(
            # The *higher* of the two, never this build's number flat.
            # `to_dict` used to stamp `CURRENT_SCHEMA_VERSION` unconditionally,
            # so running an older revision once -- bisecting, checking out
            # `main` while a branch has bumped it, verifying a release --
            # rewrote the shared `%APPDATA%` file with a lower number. The
            # migrations keyed on `raw_schema_version <` then re-fired on the
            # next run of the newer build: a deliberately cleared overlay
            # hotkey came back and a deliberately disabled silence gate turned
            # itself on. A version only ever rises.
            schema_version=max(raw_schema_version, CURRENT_SCHEMA_VERSION),
            hotkey=hotkey,
            cancel_hotkey=cancel_hotkey,
            show_overlay_hotkey=show_overlay_hotkey,
            repaste_hotkey=repaste_hotkey,
            model_size=model_size,
            language_mode=language_mode,
            custom_vocabulary=str(
                merged.get("custom_vocabulary", DEFAULT_CUSTOM_VOCABULARY)
            ),
            personal_corrections=(
                personal_corrections if isinstance(personal_corrections, str) else ""
            ),
            vad_enabled=vad_enabled,
            model_speech_detection_enabled=model_speech_detection_enabled,
            input_device_name=str(
                merged.get("input_device_name", DEFAULT_INPUT_DEVICE_NAME) or ""
            ).strip(),
            vad_energy_threshold=vad_energy_threshold,
            save_last_wav=parse_json_bool(
                merged.get("save_last_wav"), default=DEFAULT_SAVE_LAST_WAV
            ),
            save_all_recordings=parse_json_bool(
                merged.get("save_all_recordings"),
                default=DEFAULT_SAVE_ALL_RECORDINGS,
            ),
            recordings_dir=str(
                merged.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
            ).strip(),
            recordings_max_count=recordings_max_count,
            history_max_items=history_max_items,
            display_timezone=display_timezone,
            overlay_opacity_percent=overlay_opacity_percent,
            overlay_always_on_top=parse_json_bool(
                merged.get(
                    "overlay_always_on_top",
                    DEFAULT_OVERLAY_ALWAYS_ON_TOP,
                ),
                default=DEFAULT_OVERLAY_ALWAYS_ON_TOP,
            ),
            engine=engine,
            mode=mode,
            pending_model_moves=_pending_model_moves(raw, mode_moves),
            concurrent_transcription_mode=concurrent_transcription_mode,
            immediate_background_insert=parse_json_bool(
                merged.get(
                    "immediate_background_insert",
                    DEFAULT_IMMEDIATE_BACKGROUND_INSERT,
                ),
                default=DEFAULT_IMMEDIATE_BACKGROUND_INSERT,
            ),
            insert_target=insert_target,
            keep_microphone_warm=parse_json_bool(
                merged.get(
                    "keep_microphone_warm",
                    DEFAULT_KEEP_MICROPHONE_WARM,
                ),
                default=DEFAULT_KEEP_MICROPHONE_WARM,
            ),
            silence_gate_enabled=silence_gate_enabled,
            silence_gate_threshold=silence_gate_threshold,
            paste_mode=paste_mode,
            keep_transcript_in_clipboard=parse_json_bool(
                merged.get(
                    "keep_transcript_in_clipboard",
                    DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD,
                ),
                default=DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD,
            ),
            allow_insecure_key_storage=parse_json_bool(
                merged.get(
                    "allow_insecure_key_storage",
                    DEFAULT_ALLOW_INSECURE_KEY_STORAGE,
                ),
                default=DEFAULT_ALLOW_INSECURE_KEY_STORAGE,
            ),
            offline_mode=parse_json_bool(
                merged.get("offline_mode"), default=DEFAULT_OFFLINE_MODE
            ),
            keep_onnx_model_loaded=parse_json_bool(
                merged.get(
                    "keep_onnx_model_loaded",
                    DEFAULT_KEEP_ONNX_MODEL_LOADED,
                ),
                default=DEFAULT_KEEP_ONNX_MODEL_LOADED,
            ),
            local_onnx_device=normalize_local_onnx_device(
                merged.get("local_onnx_device")
            ),
            onnx_auto_preferred_devices=normalize_onnx_auto_preferred_devices(
                merged.get("onnx_auto_preferred_devices")
            ),
            start_beep_enabled=parse_json_bool(
                merged.get("start_beep_enabled"),
                default=DEFAULT_START_BEEP_ENABLED,
            ),
            start_beep_tone=start_beep_tone,
            completion_beep_enabled=parse_json_bool(
                merged.get("completion_beep_enabled"),
                default=DEFAULT_COMPLETION_BEEP_ENABLED,
            ),
            completion_beep_tone=completion_beep_tone,
            tray_middle_click_toggle=parse_json_bool(
                merged.get(
                    "tray_middle_click_toggle",
                    DEFAULT_TRAY_MIDDLE_CLICK_TOGGLE,
                ),
                default=DEFAULT_TRAY_MIDDLE_CLICK_TOGGLE,
            ),
            overlay_corner=overlay_corner,
            model_dir=str(merged.get("model_dir", DEFAULT_MODEL_DIR)).strip(),
            has_openai_key=parse_json_bool(merged.get("has_openai_key")),
            has_deepgram_key=parse_json_bool(merged.get("has_deepgram_key")),
            has_assemblyai_key=parse_json_bool(merged.get("has_assemblyai_key")),
            has_groq_key=parse_json_bool(merged.get("has_groq_key")),
            has_elevenlabs_key=parse_json_bool(merged.get("has_elevenlabs_key")),
            has_azure_key=parse_json_bool(merged.get("has_azure_key")),
            has_funasr_key=parse_json_bool(merged.get("has_funasr_key")),
            has_custom_key=parse_json_bool(merged.get("has_custom_key")),
            has_speechmatics_key=parse_json_bool(merged.get("has_speechmatics_key")),
            has_mistral_key=parse_json_bool(merged.get("has_mistral_key")),
            has_meta_key=parse_json_bool(merged.get("has_meta_key")),
            has_openrouter_key=parse_json_bool(merged.get("has_openrouter_key")),
            has_soniox_key=parse_json_bool(merged.get("has_soniox_key")),
            has_gemini_key=parse_json_bool(merged.get("has_gemini_key")),
            groq_model=remote_models["groq"],
            openai_model=remote_models["openai"],
            deepgram_model=remote_models["deepgram"],
            assemblyai_model=remote_models["assemblyai"],
            elevenlabs_model=remote_models["elevenlabs"],
            azure_speech_model=remote_models["azure"],
            azure_endpoint=azure_endpoint,
            funasr_model=remote_models["funasr"],
            custom_endpoint=_text_setting(merged.get("custom_endpoint")),
            azure_legacy_key_digest=_legacy_key_digest(raw, "azure"),
            custom_legacy_key_digest=_legacy_key_digest(raw, "custom"),
            custom_model=_text_setting(merged.get("custom_model")),
            custom_api_mode=custom_api_mode,
            custom_key_command=_text_setting(merged.get("custom_key_command")),
            custom_models=normalize_custom_models(merged.get("custom_models")),
            custom_models_endpoint=_text_setting(merged.get("custom_models_endpoint")),
            assemblyai_region=normalize_assemblyai_region(
                merged.get("assemblyai_region")
            ),
            deepgram_region=normalize_deepgram_region(merged.get("deepgram_region")),
            speechmatics_model=remote_models["speechmatics"],
            speechmatics_region=normalize_speechmatics_region(
                merged.get("speechmatics_region")
            ),
            mistral_model=remote_models["mistral"],
            meta_model=remote_models["meta"],
            openrouter_model=openrouter_model,
            openrouter_models=normalize_custom_models(merged.get("openrouter_models")),
            soniox_model=remote_models["soniox"],
            soniox_region=normalize_soniox_region(merged.get("soniox_region")),
            gemini_model=remote_models["gemini"],
            discovered_models=normalize_discovered_models(
                merged.get("discovered_models")
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = max(
            int(self.schema_version or 0), CURRENT_SCHEMA_VERSION
        )
        # The JSON shape, a list: `load` compares the file it read with this
        # payload, and a tuple never equals the list JSON gives back, so every
        # load rewrote the file.
        data["custom_models"] = list(self.custom_models)
        data["openrouter_models"] = list(self.openrouter_models)
        data["discovered_models"] = {
            engine: list(models) for engine, models in self.discovered_models.items()
        }
        for provider in ENDPOINT_KEY_PROVIDERS:
            field = f"{provider}_legacy_key_digest"
            if not data[field]:
                data.pop(field)
        return data

    def allows_legacy_endpoint_key(self, provider: str, endpoint: str) -> bool:
        digest = credential_endpoint_digest(provider, endpoint)
        if not digest:
            return False
        saved_digest = getattr(self, f"{provider}_legacy_key_digest")
        if not saved_digest:
            saved_digest = credential_endpoint_digest(
                provider, getattr(self, f"{provider}_endpoint")
            )
        return digest == saved_digest

    def with_legacy_key_routes(self, stored: AppSettings) -> AppSettings:
        """Keep raw keys tied to the first saved route, even while inaccessible."""
        changes = {}
        for provider in ENDPOINT_KEY_PROVIDERS:
            field = f"{provider}_legacy_key_digest"
            endpoint_field = f"{provider}_endpoint"
            saved_digest = getattr(stored, field)
            previous = getattr(stored, endpoint_field)
            endpoint = getattr(self, endpoint_field)
            if not saved_digest and previous != endpoint:
                previous_digest = credential_endpoint_digest(provider, previous)
                if previous_digest != credential_endpoint_digest(provider, endpoint):
                    saved_digest = previous_digest or _UNAVAILABLE_LEGACY_KEY_ROUTE
            if saved_digest != getattr(self, field):
                changes[field] = saved_digest
        return replace(self, **changes) if changes else self


def _legacy_key_digest(raw: dict[str, Any], provider: str) -> str:
    field = f"{provider}_legacy_key_digest"
    return (
        (_text_setting(raw[field]) or _UNAVAILABLE_LEGACY_KEY_ROUTE)
        if field in raw
        else ""
    )


def apply_engine_model_selection(
    settings: AppSettings,
    engine: str,
    model_value: str,
) -> AppSettings:
    """Write ``model_value`` into the model field that ``engine`` reads.

    Every engine keeps its model in its own field, so a caller that knows only
    an engine/model pair (the Settings General tab, an audio import, a history
    retranscription) needs this one mapping. An empty or unknown model leaves
    the settings untouched.
    """
    normalized_engine = str(engine or "").strip().lower()
    selected_model = str(model_value or "").strip()
    if normalized_engine == DEFAULT_ENGINE:
        if selected_model and selected_model in VALID_MODEL_SIZES:
            return replace(settings, model_size=selected_model)
        return settings
    if not selected_model:
        return settings
    field = _REMOTE_MODEL_FIELDS.get(normalized_engine)
    if field is None:
        return settings
    return replace(settings, **{field: selected_model})


_REMOTE_MODEL_FIELDS: dict[str, str] = {
    "groq": "groq_model",
    "openai": "openai_model",
    "deepgram": "deepgram_model",
    "assemblyai": "assemblyai_model",
    "elevenlabs": "elevenlabs_model",
    "azure": "azure_speech_model",
    "funasr": "funasr_model",
    "custom": "custom_model",
    "speechmatics": "speechmatics_model",
    "mistral": "mistral_model",
    "meta": "meta_model",
    "openrouter": "openrouter_model",
    "soniox": "soniox_model",
    "gemini": "gemini_model",
}

# Which field carries each remote engine's data-residency region; an engine
# missing here has no region setting. Read by the controller's runtime
# identity and by the Settings dialog's region selectors.
_REMOTE_REGION_FIELDS: dict[str, str] = {
    "assemblyai": "assemblyai_region",
    "deepgram": "deepgram_region",
    "speechmatics": "speechmatics_region",
    "soniox": "soniox_region",
}


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or settings_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = lock_for_path(self._path)
        # Keys the last `load` found that this build does not know. Kept so
        # that a plain `save(settings)` -- which is what the Settings dialog,
        # the overlay pin button and the opacity slider all do -- writes them
        # back instead of deleting a newer build's settings.
        self._unknown_keys: dict[str, object] = {}

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> AppSettings:
        return self._load(require_readable=False)

    def load_for_edit(self) -> AppSettings:
        """Read the settings to be merged into a write, or raise on unknown data."""
        return self._load(require_readable=True)

    def update_fields(self, **edits: Any) -> None:
        """Apply an edit to the committed settings under the store lock."""
        with self._lock:
            self.save(replace(self.load_for_edit(), **edits))

    def _read_payload(self) -> tuple[dict[str, Any] | None, str]:
        # A saved settings object always has fields. Normalizing an empty
        # primary to defaults would also replace the user's backup and could
        # turn unlimited history into the default finite retention limit.
        return load_json_with_backup(self._path, expected_type=dict, is_usable=bool)

    def _backup_history_limit(self) -> int | None:
        try:
            with backup_path(self._path).open(encoding="utf-8") as backup:
                payload = json.load(backup)
        except (FileNotFoundError, RecursionError, ValueError):
            return None
        if not isinstance(payload, dict) or not payload:
            return None
        schema_version = _int_or_none(payload.get("schema_version")) or 0
        return _parse_history_limit(
            payload.get("history_max_items", DEFAULT_HISTORY_MAX_ITEMS), schema_version
        )

    def _history_limit_after_reset(self) -> int:
        return self._history_limit_with_room(DEFAULT_HISTORY_MAX_ITEMS) or 0

    def _history_limit_with_room(self, limit: int) -> int | None:
        if limit == 0:
            return 0
        history_path = transcript_history_path(root=self._path.parent)
        count = TranscriptHistoryStore.snapshot_count(history_path)
        if count is None:
            return None
        if count >= limit:
            # A recovered limit needs room for the first append. The user can
            # still choose a finite limit through the usual confirmation.
            return 0
        return limit

    def _load(self, *, require_readable: bool) -> AppSettings:
        with self._lock:
            # Both, and this is the worst of the five stores that had
            # this guard: on a missing primary it writes defaults *and*
            # `save` refreshes the `.bak`, so an externally deleted
            # `settings.json` silently reset every setting and destroyed the
            # one remaining copy in the same call.
            if not self._path.exists() and not backup_path(self._path).exists():
                settings = AppSettings(
                    history_max_items=self._history_limit_after_reset()
                )
                self.save(settings)
                return settings

            payload, source = self._read_payload()
            # The backup answered and the primary is there, unopened.
            # The rewrite below is skipped rather than attempted and refused:
            # `save` probes the file and raises `StoreUnavailableError` for
            # exactly this state, so every load logged "Could not rewrite" for
            # a rewrite that was never going to be made, and the settings
            # themselves are answered from the backup.
            primary_unreadable = source == SOURCE_BACKUP_PRIMARY_UNREADABLE
            if primary_unreadable or source == SOURCE_UNREADABLE:
                note_unreadable_store(self._path)
                if require_readable:
                    raise store_unavailable_error(self._path)
            if source == SOURCE_UNREADABLE:
                # The file is there and could not be opened. Defaults are
                # returned so the app still starts, but nothing is moved and
                # nothing is written: quarantining would rename the user's
                # settings out from under the name the next load reads, and
                # the missing-both branch above would save these defaults
                # over them. Writers use load_for_edit() so these defaults
                # cannot be mistaken for the settings they should merge.
                return AppSettings()
            if payload is None:
                quarantine_corrupt_file(self._path, include_backup=True)
                return AppSettings(history_max_items=self._history_limit_after_reset())

            raw = dict(payload)

            settings = AppSettings.from_dict(raw)
            can_normalize = not primary_unreadable
            invalid_limit = _exact_int_or_none(raw.get("history_max_items")) is None
            if can_normalize and (invalid_limit or source == "backup"):
                # The rest of this snapshot can still be newer than the backup.
                try:
                    limit = (
                        self._backup_history_limit()
                        if source == "primary" and "history_max_items" in raw
                        else None
                    )
                except OSError as exc:
                    note_unreadable_store(self._path)
                    if require_readable:
                        raise store_unavailable_error(backup_path(self._path)) from exc
                    # Keep both snapshots until we can recover the actual limit.
                    can_normalize = False
                    limit = None
                if can_normalize:
                    candidate = settings.history_max_items if limit is None else limit
                    limit = self._history_limit_with_room(candidate)
                    if limit is None:
                        if require_readable:
                            history_path = transcript_history_path(
                                root=self._path.parent
                            )
                            raise store_unavailable_error(history_path)
                        # A transient history read failure must leave the
                        # recovered limit available to verify on a later read.
                        can_normalize = False
                settings = replace(settings, history_max_items=limit or 0)
            payload = settings.to_dict()
            # Keys this build does not know are a newer build's, and dropping
            # them is how a shared settings file loses a setting just because
            # an older revision was run once. They are carried through
            # untouched; nothing here interprets them. A setting this build
            # removed is not a newer build's and is dropped
            # (`_REMOVED_SETTING_KEYS`).
            unknown = {
                name: raw[name]
                for name in raw.keys() - payload.keys() - _REMOVED_SETTING_KEYS
            }
            # Remembered whether or not a rewrite follows: the common case is
            # that no rewrite is needed, and a later plain `save` still has to
            # carry them.
            self._unknown_keys = dict(unknown)
            # Compared against exactly what `save` would write, not against
            # `payload` alone. `payload` never contains the unknown keys, so
            # `raw != payload` was structurally true for as long as any
            # existed: every single `load()` rewrote `settings.json` *and*
            # refreshed its `.bak` -- on the Qt thread, and destroying the one
            # older copy a backup exists to be.
            if can_normalize and (
                source == "backup" or raw != self._payload_for_save(settings, unknown)
            ):
                # Guarded: the settings are already parsed and correct.
                # This write only persists the normalisation, so letting it
                # escape turned a successful read into a startup failure --
                # measured on an unwritable profile, `load()` raised
                # `PermissionError` and the app could not build its first
                # window, for settings it had just read. A migration that
                # cannot be written simply runs again next time.
                try:
                    self._write(settings, unknown)
                except OSError:
                    _LOGGER.exception(
                        "Could not rewrite %s after normalising it", self.path
                    )

            return settings

    def clear_model_notice(self, moves: list[dict[str, str]] | None = None) -> None:
        """Forget pending retired-model moves: the tray has shown them.

        `moves` names the ones shown (all of them when omitted); the others stay
        pending, which is how a notice shown in two balloons is cleared half by
        half. The moves themselves were saved by the load that found them; only
        the announcement is pending, and it stays in the file until this call.
        It runs from a timer callback, so a file that cannot be written is
        logged and the notice stays pending for the next start.
        """
        shown = {(m["engine"], m["from"], m["to"]) for m in moves or []}
        with self._lock:
            try:
                settings = self.load_for_edit()
                if not settings.pending_model_moves:
                    return
                left = (
                    [
                        m
                        for m in settings.pending_model_moves
                        if (m["engine"], m["from"], m["to"]) not in shown
                    ]
                    if moves is not None
                    else []
                )
                self._write(replace(settings, pending_model_moves=left), None)
            except OSError:
                _LOGGER.warning(
                    "Could not clear the pending model notice in %s; it stays pending",
                    self.path,
                    exc_info=True,
                )

    def _payload_for_save(
        self,
        settings: AppSettings,
        extra: dict[str, object] | None = None,
    ) -> dict[str, Any]:
        """Exactly the object `save` writes, so `load` can compare against it.

        Built in one place because `load` decides whether a rewrite is needed
        by comparing the file it read with the file a save would produce. Two
        separate expressions drifted immediately: the comparison ignored the
        preserved unknown keys, so a file holding any of them was rewritten on
        every load, for ever.
        """
        payload = settings.to_dict()
        # `extra` comes either from `load` (the keys it just read from this
        # same file) or from the store's memory of that load. A known field
        # can never be overwritten: both are built as
        # `raw.keys() - payload.keys()`.
        for name, value in (extra or {}).items():
            payload.setdefault(name, value)

        for secret_key in (
            "openai_api_key",
            "deepgram_api_key",
            "assemblyai_api_key",
            "groq_api_key",
            "elevenlabs_api_key",
            "azure_api_key",
            "funasr_api_key",
            "custom_api_key",
            "speechmatics_api_key",
            "mistral_api_key",
            "meta_api_key",
            "openrouter_api_key",
            "soniox_api_key",
            "gemini_api_key",
        ):
            payload.pop(secret_key, None)
        return payload

    def save(
        self,
        settings: AppSettings,
        *,
        extra: dict[str, object] | None = None,
    ) -> None:
        """Write `settings`, except for the pending retired-model moves.

        Those belong to the file: a load adds them and `clear_model_notice`
        removes them. Every other caller holds a copy that is older than that
        (the controller's own, written by the overlay's Lang menu, opacity
        slider, pin button and microphone menu), and writing its list back
        either brought a shown notice back or dropped one not yet shown.
        """
        with self._lock:
            # The same recovering read `load` uses: with the primary missing or
            # damaged, the backup still holds the moves, and a save that wrote
            # `[]` here wrote it into the backup too.
            payload, source = self._read_payload()
            if source in (SOURCE_UNREADABLE, SOURCE_BACKUP_PRIMARY_UNREADABLE):
                note_unreadable_store(self._path)
                raise store_unavailable_error(self._path)
            stored = _valid_moves(_stored_moves(payload)) if payload else []
            withdraws_insecure_fallback = (
                not settings.allow_insecure_key_storage
                and payload is not None
                and parse_json_bool(payload.get("allow_insecure_key_storage"))
            )
            if withdraws_insecure_fallback and source != "primary":
                # Recovery may not have been able to republish the primary.
                # Never retire the only usable settings snapshot.
                raise store_unavailable_error(self._path)
            self._write(
                replace(settings, pending_model_moves=stored),
                extra,
                retire_backup=withdraws_insecure_fallback,
            )

    def _write(
        self,
        settings: AppSettings,
        extra: dict[str, object] | None,
        *,
        retire_backup: bool = False,
    ) -> None:
        with self._lock:
            # Before anything is written: a `settings.json` that is there and
            # cannot be opened must not be replaced. Every save writes the
            # whole file, and the dialog builds it by merging its edits onto
            # a fresh `load()` -- which answers defaults when it could not
            # read the file, so the save would put defaults plus those edits
            # over every hotkey, device and provider choice in it. The guard
            # is here rather than in `load` because the overlay opacity
            # slider and pin button save through stores that never loaded.
            refuse_to_overwrite_unreadable(self._path)
            # Every other caller passes nothing, and used to drop the unknown
            # keys `load` had just gone to the trouble of preserving -- so
            # they survived exactly until the first Settings save, or until
            # the overlay pin button wrote the file. Remembering them here is
            # what makes the preservation mean anything.
            if extra is None:
                extra = self._unknown_keys
            else:
                self._unknown_keys = dict(extra)
            payload = self._payload_for_save(settings, extra)

            atomic_write_json(
                self._path,
                payload,
                ensure_ascii=True,
                keep_backup=True,
                # An ordinary backup refresh can fail after the primary commits.
                # The previous backup must not be able to grant fallback again.
                publish=publish_after_retiring_backup if retire_backup else None,
            )


def normalize_local_onnx_device(value: Any) -> str:
    """Normalize the stored local ONNX execution-device policy.

    An unknown or missing value falls back to ``auto`` rather than failing the
    load, so a settings file written by a newer build (or hand-edited) still
    opens with working defaults.
    """
    device = str(value or "").strip().lower()
    if device in LOCAL_WEBGPU_DEVICE_POLICIES:
        return device
    return DEFAULT_LOCAL_ONNX_DEVICE


def normalize_onnx_auto_preferred_devices(value: Any) -> dict[str, str]:
    """Normalize the per-model device a benchmark measured as fastest.

    The map comes out of a JSON file a user can edit and a newer build can have
    written, and it decides which device a model is loaded on -- so an entry is
    kept only when its key names a model whose runtime reads a device at all
    and its value is a device a benchmark case can actually report. Everything
    else is dropped rather than carried: there is no schema bump behind this
    field, so a value from any build has to be judged on what it says.

    Returns a new dict with sorted keys, and never raises. The result is stored
    on ``AppSettings`` and shared by ``dataclasses.replace`` across snapshots,
    which is why callers must build a new dict rather than mutate this one.
    """
    if not isinstance(value, dict):
        return {}
    cleaned: dict[str, str] = {}
    for model, device in value.items():
        if not isinstance(model, str) or model not in DEVICE_AWARE_LOCAL_MODELS:
            continue
        # `isinstance` rather than `str(device)`: a bool, a number or a nested
        # object is damage, and rendering it into a string could only ever
        # produce a device name by accident.
        if not isinstance(device, str):
            continue
        normalized = device.strip().lower()
        if normalized in ONNX_MEASURABLE_DEVICES:
            cleaned[model] = normalized
    return {model: cleaned[model] for model in sorted(cleaned)}


def custom_endpoint_identity(endpoint: str) -> str:
    """A base URL as compared for `listed_custom_models`: a trailing slash
    or surrounding blanks do not make another endpoint."""
    return str(endpoint or "").strip().rstrip("/")


def listed_custom_models(settings: AppSettings) -> tuple[str, ...]:
    """The saved model list, if it was listed by the saved base URL."""
    if custom_endpoint_identity(settings.custom_models_endpoint) != (
        custom_endpoint_identity(settings.custom_endpoint)
    ):
        return ()
    return tuple(settings.custom_models)


# The engines whose model is free text with a list the user refreshes: the
# endpoint (or OpenRouter) decides what is offered, so there is no roster.
LISTED_MODEL_ENGINES = ("custom", "openrouter")


def listed_models(settings: AppSettings, engine: str) -> tuple[str, ...]:
    """The saved Refresh list of `engine`: the custom endpoint's (for its
    shown URL), OpenRouter's, or a roster engine's `discovered_models`; ()
    for an engine without one."""
    if engine == "custom":
        return listed_custom_models(settings)
    if engine == "openrouter":
        return tuple(settings.openrouter_models)
    return tuple(settings.discovered_models.get(engine, ()))


def normalize_discovered_models(value: Any) -> dict[str, tuple[str, ...]]:
    """The saved Refresh lists of the roster engines that have one: only the
    engines of `REMOTE_MODEL_LIST_ENGINES`, each list cleaned like
    `custom_models`, empty lists dropped. A hand-edited entry for another
    engine is dropped rather than offered under a picker it does not fit."""
    if not isinstance(value, dict):
        return {}
    lists = {
        engine: normalize_custom_models(value.get(engine))
        for engine in REMOTE_MODEL_LIST_ENGINES
    }
    return {engine: models for engine, models in lists.items() if models}


def normalize_custom_models(value: Any) -> tuple[str, ...]:
    """The custom endpoint's listed model ids: strings only, stripped, no
    empties or repeats, in the order the endpoint gave them. Anything else in
    a hand-edited file is dropped rather than rendered into a model id."""
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(
        dict.fromkeys(text for text in (_text_setting(item) for item in value) if text)
    )


def preferred_onnx_device(settings: Any) -> str:
    """The device ``auto`` should start with for the *selected* model, or "".

    One reader, so the factory, the controller's runtime identity and the note
    under the picker cannot disagree about the order a dictation will run in.
    It decides on ``model_size`` and the policy alone and never looks at the
    engine, because ``create_transcriber`` also falls back to the local path
    for an unknown engine -- matching ``_create_local_transcriber`` exactly.

    ``getattr`` with defaults the way the factory does it: callers pass
    ``SimpleNamespace`` settings, and a snapshot from before this field
    existed has to answer "nothing measured" rather than raise.
    """
    model_size = str(getattr(settings, "model_size", "") or "")
    default_order = onnx_auto_device_order(model_size)
    if not default_order:
        return ""
    stored = normalize_onnx_auto_preferred_devices(
        getattr(settings, "onnx_auto_preferred_devices", None)
    )
    return effective_preferred_device(
        getattr(settings, "local_onnx_device", DEFAULT_LOCAL_ONNX_DEVICE),
        stored.get(model_size, ""),
        default_order,
    )


def auto_first_onnx_device(model_size: str, preferred_devices: Any) -> str:
    """The device ``auto`` tries first for ``model_size`` under a stored map.

    "" for a model whose runtime takes no device. Asked with the map from
    before and after a benchmark wrote to it, it says whether that run really
    moved anything: a measured device that already leads the chain does not.
    """
    order = onnx_auto_device_order(model_size)
    if not order:
        return ""
    stored = normalize_onnx_auto_preferred_devices(preferred_devices)
    return order_with_preferred_device(order, stored.get(model_size, ""))[0]


def _normalize_hotkey(value: str, *, default: str) -> str:
    hotkey = (value or "").strip()
    if not hotkey:
        return default
    try:
        parse_hotkey(hotkey)
    except ValueError:
        return default
    return hotkey


def _normalize_optional_hotkey(value: str, *, default: str) -> str:
    """Normalize a hotkey whose empty value means "deliberately disabled".

    Unlike ``_normalize_hotkey``, an empty value stays empty; only an invalid
    non-empty value falls back to the default combo.
    """
    hotkey = (value or "").strip()
    if not hotkey:
        return ""
    try:
        parse_hotkey(hotkey)
    except ValueError:
        return default
    return hotkey
