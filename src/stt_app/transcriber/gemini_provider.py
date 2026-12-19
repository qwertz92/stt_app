"""Google Gemini Transcribe 1 remote transcription provider (batch only).

`POST https://generativelanguage.googleapis.com/v1beta/interactions` with the
key in the `x-goog-api-key` header and a JSON body: `model`, `input` (one
`audio` content block, the WAV base64-encoded inline), `store: false` and
`generation_config.transcription_config` (`mode`, optional `language_codes`
and `custom_vocabulary`). The answer is an Interaction: `status`, and `steps`
whose `model_output` step holds `text` content blocks. Pages read on
2026-12-08 for the original integration and referenced in `docs/agents/remote-providers.md`:
https://aistudio.google.com/docs/transcribe.md,
https://aistudio.google.com/api-reference/interactions-api/create-interaction.md,
https://aistudio.google.com/docs/api-errors.md.
"""

from __future__ import annotations

import base64
import io
import json
import urllib.error
import urllib.request
import wave
from pathlib import Path

from ..config import (
    AUDIO_SAMPLE_RATE,
    DEFAULT_CUSTOM_VOCABULARY,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_LANGUAGE_MODE,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    ENGINE_LABELS,
    GEMINI_CUSTOM_VOCABULARY_MAX_TERMS,
    GEMINI_LANGUAGE_CODES,
    language_modes_for_selection,
    parse_custom_vocabulary,
    remote_batch_part_limit,
    remote_model_choice,
)
from ..ssl_utils import is_ssl_error as _is_ssl_error
from ._audio_decode import pcm16_wav_of
from ._audio_parts import transcribe_in_parts, wav_seconds
from ._http_utils import (
    format_ssl_error_message,
    html_error_page,
    http_error_suffix,
    json_from_reply,
    key_redactor,
    missing_field_error,
    open_request,
    recovered_text_suffix,
    reply_error_text,
    web_page_error,
)
from .base import (
    AudioInput,
    ITranscriber,
    ProgressReporter,
    StreamingCallback,
    TranscriptionCanceled,
    TranscriptionError,
    marks_model_refusal,
    names_a_typed_model,
    typed_model_note,
)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_INTERACTIONS_URL = f"{GEMINI_API_BASE}/interactions"
_MODELS_URL = f"{GEMINI_API_BASE}/models"
_PROVIDER_NAME = ENGINE_LABELS["gemini"]
_UPLOAD_PROGRESS = "Uploading audio to Google Gemini and waiting for transcription..."
# The bound of a request that only checks the key, as the other engines' tests.
_KEY_CHECK_TIMEOUT_S = 15
# A request is synchronous: the answer comes once the whole part is
# transcribed. Google gives no processing time per minute of audio, so the
# socket timeout is this base plus the part's own duration, as Azure's is.
_REQUEST_BASE_TIMEOUT_S = 120
# `verbatim`, Google's default, sent so that no vendor default decides:
# "an exact word-for-word transcript", with punctuation and casing (measured on
# both test clips, docs/agents/remote-providers.md). `smart` is not used: it
# also rewrites what was said ("Inline self-corrections"), structures it into
# lists, and applies spoken editing commands ("Voice editing (enabled by
# default)"), so a dictated sentence that sounds like an instruction would be
# carried out instead of written down.
_TRANSCRIPTION_MODE = "verbatim"
# `Interaction.status` of an answer whose text is the whole transcript; every
# other documented value (`failed`, `cancelled`, `incomplete` "e.g. hitting
# max_tokens", `requires_action`, `requires_continuation`, `in_progress`) is
# not a finished transcript.
_COMPLETED = "completed"


def _is_app_recording(audio: bytes) -> bool:
    """Whether ``audio`` is already the WAV this engine sends: 16 kHz, mono,
    16-bit PCM (every recording the app makes)."""
    try:
        with wave.open(io.BytesIO(audio), "rb") as handle:
            return (
                handle.getnchannels() == 1
                and handle.getsampwidth() == 2
                and handle.getframerate() == AUDIO_SAMPLE_RATE
            )
    except Exception:
        return False


# How many digits of an error code the message shows: a server may send any
# integer, and the message reaches the overlay.
_ERROR_CODE_MAX_DIGITS = 12


def _error_of(parsed: object, redact) -> str:
    """What an `error` member of a 200 reply says, or "" when there is none.

    A member that is empty (`null`, `{}`, `[]`, `""`, `0`) or blank is no error. Any
    other is one, whether or not it holds a message: its message (as
    `reply_error_text` reads it for every engine), else its numeric `code`,
    else a fixed sentence. An object whose `code` is 0 and that has no message
    is a success status, not an error. Only the first is server text, and it is
    redacted.
    """
    error = parsed.get("error") if isinstance(parsed, dict) else None
    if not error or (isinstance(error, str) and not error.strip()):
        return ""
    text = reply_error_text(parsed, redact)
    if text:
        return text
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, int) and not isinstance(code, bool):
        if code == 0:
            # google.rpc `OK`: a status object that reports success.
            return ""
        digits = str(code)
        if len(digits) > _ERROR_CODE_MAX_DIGITS:
            digits = f"{digits[:_ERROR_CODE_MAX_DIGITS]}..."
        return f"error code {digits}"
    return "an error object without a message"


def _error_in_a_200_reply(
    prefix: str, error_text: str, recovered: str = ""
) -> TranscriptionError:
    return TranscriptionError(
        f"{prefix}: the server answered HTTP 200 with an error: {error_text}{recovered}"
    )


def _transcript_of(parsed: object, *, redact) -> str:
    """The transcript in an Interaction, or an error naming what came instead.

    The text is every `text` content block of the `model_output` steps,
    joined. A completed answer without one is silence (""); an answer
    without a `steps` list, a step or content block that is not an object, a
    `model_output` whose `content` is there and no list, a text block whose
    `text` is not a string, a status other than `completed` or an `error`
    object is an error (the object's message is quoted; an unknown step or
    block type is skipped, the API may add some) -- read as silence or as a
    transcript, a part of a split recording would be dropped or a cut
    transcript pasted as if whole.
    The text found before such an error is named in it, whichever block was
    unreadable.
    """
    prefix = f"{_PROVIDER_NAME} transcription failed"
    status = parsed.get("status") if isinstance(parsed, dict) else None
    steps = parsed.get("steps") if isinstance(parsed, dict) else None
    if not isinstance(steps, list) and (
        status == _COMPLETED or not isinstance(status, str)
    ):
        # No Interaction at all (a gateway's `{"error": ...}` is quoted, also one
        # that holds only a code), or a completed one without its output.
        error_text = _error_of(parsed, redact)
        if error_text:
            raise _error_in_a_200_reply(prefix, error_text)
        raise missing_field_error(parsed, prefix=prefix, field="steps", redact=redact)
    texts: list[str] = []
    unreadable = ""
    for step in steps if isinstance(steps, list) else ():
        if not isinstance(step, dict):
            unreadable = unreadable or "the answer holds a step that is not an object."
            continue
        if step.get("type") != "model_output":
            continue
        content = step.get("content")
        if content is not None and not isinstance(content, list):
            unreadable = unreadable or (
                "the answer holds a model_output step with content that is not a list."
            )
            continue
        for block in content or ():
            if not isinstance(block, dict):
                unreadable = unreadable or (
                    "the answer holds a content block that is not an object."
                )
                continue
            if block.get("type") != "text":
                continue
            text = block.get("text")
            if not isinstance(text, str):
                unreadable = unreadable or (
                    "the answer holds a text block without text."
                )
                continue
            texts.append(text)
    transcript = " ".join(text.strip() for text in texts if text.strip())
    error_text = _error_of(parsed, redact)
    # Text found in an answer that then raises may be cut short: it is named
    # in the error, never returned as if it were the whole transcript.
    recovered = recovered_text_suffix([redact(transcript)], "")
    if status != _COMPLETED or error_text:
        if status == _COMPLETED:
            raise _error_in_a_200_reply(prefix, error_text, recovered)
        shown = redact(str(status))[:40]
        said = f" Google said: {error_text}" if error_text else ""
        raise TranscriptionError(
            f"{prefix}: Google ended the transcription with status '{shown}', so "
            f"the text may be incomplete.{said}{recovered}"
        )
    if unreadable:
        # Only now: an `error` object or an unfinished status says more.
        raise TranscriptionError(f"{prefix}: {unreadable}{recovered}")
    return transcript


class GeminiTranscriber(ProgressReporter, ITranscriber):
    def __init__(
        self,
        api_key: str,
        language_mode: str = DEFAULT_LANGUAGE_MODE,
        model: str = DEFAULT_GEMINI_MODEL,
        custom_vocabulary: str = DEFAULT_CUSTOM_VOCABULARY,
        silence_gate_threshold: float = DEFAULT_SILENCE_GATE_THRESHOLD,
    ) -> None:
        ProgressReporter.__init__(self)
        if not api_key:
            raise TranscriptionError(
                "Google Gemini API key is missing. Enter your key in Settings -> "
                "Providers."
            )
        self._api_key = api_key
        self._scrub = key_redactor(api_key)
        # A typed id is kept as typed (docs/agents/remote-providers.md).
        self._model = remote_model_choice("gemini", model)
        self._typed_model_note = typed_model_note("gemini", self._model, "Google")
        self.set_language_mode(language_mode)
        self._vocabulary = parse_custom_vocabulary(custom_vocabulary)[
            :GEMINI_CUSTOM_VOCABULARY_MAX_TERMS
        ]
        self._silence_gate_threshold = float(silence_gate_threshold)

    def _normalize_language_mode(self, mode: str) -> str:
        normalized = (mode or DEFAULT_LANGUAGE_MODE).strip().lower()
        if normalized not in language_modes_for_selection("gemini", self._model):
            normalized = DEFAULT_LANGUAGE_MODE
        return normalized

    def _format_error(self, exc: Exception) -> str:
        if _is_ssl_error(exc):
            return format_ssl_error_message(_PROVIDER_NAME)
        return self._scrub(str(exc))

    def _transcription_config(self) -> dict[str, object]:
        config: dict[str, object] = {"mode": _TRANSCRIPTION_MODE}
        if self._language_mode != DEFAULT_LANGUAGE_MODE:
            config["language_codes"] = [GEMINI_LANGUAGE_CODES[self._language_mode]]
        if self._vocabulary:
            config["custom_vocabulary"] = list(self._vocabulary)
        return config

    def _request_body(self, wav: bytes) -> bytes:
        return json.dumps(
            {
                "model": self._model,
                "input": [
                    {
                        "type": "audio",
                        "data": base64.b64encode(wav).decode("ascii"),
                        "mime_type": "audio/wav",
                    }
                ],
                # "By default, the API stores all Interaction objects" for 55
                # days (paid tier) or one day (free tier); a dictation is never
                # read back, so it is not stored.
                "store": False,
                "generation_config": {
                    "transcription_config": self._transcription_config()
                },
            }
        ).encode("utf-8")

    def _wav_for_gemini(self, audio_source: AudioInput) -> AudioInput:
        """The recording as a 16 kHz mono 16-bit WAV.

        The app's own recording goes out byte for byte. Anything else the
        decoder reads -- another rate, stereo, MP3, M4A, FLAC -- is converted
        first, so that a long import can be cut into parts like a recording.
        """
        if isinstance(audio_source, (bytes, bytearray)):
            audio = bytes(audio_source)
            source: Path | io.BytesIO = io.BytesIO(audio)
        else:
            source = Path(audio_source)
            audio = source.read_bytes()
        if _is_app_recording(audio):
            return audio_source
        try:
            return pcm16_wav_of(
                source,
                target_rate=AUDIO_SAMPLE_RATE,
                check_canceled=self._raise_if_batch_upload_canceled,
            )
        except TranscriptionError as exc:
            if type(exc) is not TranscriptionError:
                raise
            raise TranscriptionError(f"{_PROVIDER_NAME}: {exc}") from exc

    @names_a_typed_model
    def transcribe_batch(self, audio_source: AudioInput) -> str:
        try:
            wav = self._wav_for_gemini(audio_source)
        except OSError as exc:
            raise TranscriptionError(
                f"{_PROVIDER_NAME} transcription failed: {self._format_error(exc)}"
            ) from exc
        return transcribe_in_parts(
            wav,
            self._transcribe_request,
            limit=remote_batch_part_limit("gemini", self._model),
            progress_text=_UPLOAD_PROGRESS,
            raise_if_canceled=self._raise_if_batch_upload_canceled,
            silence_threshold=self._silence_gate_threshold,
        )

    @marks_model_refusal
    def _transcribe_request(self, audio_source: AudioInput, progress_text: str) -> str:
        """One request, for a whole recording or one part of it."""
        try:
            audio = (
                bytes(audio_source)
                if isinstance(audio_source, (bytes, bytearray))
                else Path(audio_source).read_bytes()
            )
            request = urllib.request.Request(
                _INTERACTIONS_URL, data=self._request_body(audio), method="POST"
            )
            request.add_header("x-goog-api-key", self._api_key)
            request.add_header("Content-Type", "application/json")
            request.add_header("Accept", "application/json")
            self._emit_progress(progress_text)
            self._raise_if_batch_upload_canceled()
            with open_request(
                request,
                timeout=_REQUEST_BASE_TIMEOUT_S + wav_seconds(audio),
                provider_name=_PROVIDER_NAME,
                check_upload=self._raise_if_batch_upload_canceled,
            ) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as exc:
            raise self._http_failure(exc) from exc
        except (TranscriptionCanceled, TranscriptionError):
            raise
        except Exception as exc:
            raise TranscriptionError(
                f"{_PROVIDER_NAME} transcription failed: {self._format_error(exc)}"
            ) from exc
        parsed = json_from_reply(
            payload,
            prefix=f"{_PROVIDER_NAME} transcription failed",
            redact=self._scrub,
        )
        return _transcript_of(parsed, redact=self._scrub)

    def _http_failure(
        self, exc: urllib.error.HTTPError, *, listing: bool = False
    ) -> TranscriptionError:
        """A sentence per documented status (https://aistudio.google.com/docs/
        api-errors.md); the vendor's own message follows where it says what to
        change (Google's 429 names the tier's limit and the wait).

        A web page instead of Google's JSON is a proxy's or a firewall's
        answer, whatever its status, and is named as such before any sentence
        that would blame the key. `listing` is the Test's model list, which
        neither transcribes nor names a model.
        """
        page = html_error_page(exc, self._scrub)
        if page:
            return web_page_error(
                _PROVIDER_NAME,
                "Google",
                exc.code,
                page,
                "generativelanguage.googleapis.com",
            )
        detail = http_error_suffix(exc, self._scrub)
        if exc.code == 400 and "API key" in detail:
            # Google answers an unknown key with 400 `INVALID_ARGUMENT` "API
            # key not valid", not with the documented 401.
            return TranscriptionError(
                f"{_PROVIDER_NAME}: the API key was refused (HTTP 400){detail}"
            )
        if exc.code == 401:
            return TranscriptionError(
                f"{_PROVIDER_NAME}: Authentication failed (HTTP 401). "
                "The API key is invalid or expired."
            )
        if exc.code == 402:
            return TranscriptionError(
                f"{_PROVIDER_NAME}: the prepaid credit is used up (HTTP 402){detail}"
            )
        if exc.code == 403:
            refused = "list the models" if listing else "use this model"
            return TranscriptionError(
                f"{_PROVIDER_NAME}: the key may not {refused} or the project "
                f"is restricted (HTTP 403){detail}"
            )
        if exc.code == 429:
            return TranscriptionError(
                f"{_PROVIDER_NAME}: rate limit or quota exceeded (HTTP 429){detail}"
            )
        failed = (
            ": the model list request failed" if listing else " transcription failed"
        )
        return TranscriptionError(f"{_PROVIDER_NAME}{failed} (HTTP {exc.code}){detail}")

    def test_connection(self) -> tuple[bool, str]:
        """The model list: a documented, key-protected request that spends no
        audio and no quota of the speech model."""
        request = urllib.request.Request(_MODELS_URL, method="GET")
        request.add_header("x-goog-api-key", self._api_key)
        request.add_header("Accept", "application/json")
        try:
            with open_request(
                request, timeout=_KEY_CHECK_TIMEOUT_S, provider_name=_PROVIDER_NAME
            ) as resp:
                payload = resp.read()
            body = json_from_reply(payload, prefix=_PROVIDER_NAME, redact=self._scrub)
            models = body.get("models") if isinstance(body, dict) else None
            if not isinstance(models, list):
                raise missing_field_error(
                    body, prefix=_PROVIDER_NAME, field="models", redact=self._scrub
                )
        except urllib.error.HTTPError as exc:
            return False, str(self._http_failure(exc, listing=True))
        except TranscriptionError as exc:
            return False, str(exc)
        except Exception as exc:
            return False, self._scrub(f"Connection failed: {self._format_error(exc)}")
        return True, "Connection OK — API key is valid."

    def start_stream(self, on_partial: StreamingCallback | None = None) -> None:
        raise NotImplementedError(
            "Google Gemini streaming is not implemented in this project. "
            "Use batch mode, or use an engine that streams."
        )

    def push_audio_chunk(
        self, chunk: bytes, *, block_timeout_s: float | None = None
    ) -> None:
        raise NotImplementedError(
            "Google Gemini streaming is not implemented in this project."
        )

    def stop_stream(self) -> str:
        raise NotImplementedError(
            "Google Gemini streaming is not implemented in this project."
        )

    def abort_stream(self) -> None:
        raise NotImplementedError(
            "Google Gemini streaming is not implemented in this project."
        )
