"""Azure LLM Speech (MAI-Transcribe) remote transcription provider.

Batch transcription via Azure Speech "fast transcription" REST API with
enhanced mode enabled (`:transcribe` endpoint). This is a remote, cloud-only
service from Microsoft Foundry; there is no local/ONNX runtime for it.

The enhanced mode is backed by the Microsoft AI (MAI) team's MAI-Transcribe
model (`mai-transcribe-2.5`), which combines a speech model with an LLM for high
accuracy and multilingual support.

Unlike the other remote providers, Azure needs *two* pieces of configuration:
an API key (the Speech resource key) and a per-resource endpoint, for example
``https://<resource>.cognitiveservices.azure.com``. Both are required.

Docs: https://learn.microsoft.com/azure/ai-services/speech-service/llm-speech
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import NoneType

from ..config import (
    AUDIO_SAMPLE_RATE,
    AZURE_API_MODEL_NAMES,
    AZURE_LOCALE_OVERRIDES,
    AZURE_SPEECH_API_VERSION,
    DEFAULT_AZURE_SPEECH_MODEL,
    DEFAULT_LANGUAGE_MODE,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    language_modes_for_selection,
    remote_batch_part_limit,
    remote_model_choice,
)
from ..ssl_utils import is_ssl_error as _is_ssl_error
from ._audio_parts import transcribe_in_parts, wav_seconds
from ._http_utils import (
    audio_content_type,
    format_ssl_error_message,
    http_error_suffix,
    json_from_reply,
    key_redactor,
    missing_field_error,
    multipart_form_data,
    normalize_transcript_text,
    open_request,
    read_http_error_detail,
    reply_error_text,
)
from ._pcm_audio import pcm16_wav_bytes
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

_TRANSCRIBE_PATH = "/speechtotext/transcriptions:transcribe"
_UPLOAD_PROGRESS = (
    "Uploading audio to Azure LLM Speech and waiting for transcription..."
)
_AZURE_SPEECH_HOST_SUFFIXES = (
    ".cognitiveservices.azure.com",
    ".api.cognitive.microsoft.com",
)


def normalize_azure_endpoint(endpoint: str) -> str:
    """Return a clean ``https://host`` base URL for a Speech resource.

    Accepts a full endpoint URL, a bare host, or just the resource name.
    Raises :class:`TranscriptionError` when *endpoint* is empty.
    """
    value = (endpoint or "").strip()
    if not value:
        raise TranscriptionError(
            "Azure endpoint is missing. Enter your Speech resource endpoint "
            "(for example https://<resource>.cognitiveservices.azure.com) in "
            "Settings -> Providers."
        )
    if "://" not in value:
        # Bare host ("res.cognitiveservices.azure.com") or resource name ("res").
        if "." not in value:
            value = f"{value}.cognitiveservices.azure.com"
        value = f"https://{value}"
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise TranscriptionError(f"Azure endpoint is invalid: {exc}") from exc
    hostname = str(parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme.lower() != "https":
        raise TranscriptionError("Azure endpoint must use HTTPS.")
    if parsed.username is not None or parsed.password is not None:
        raise TranscriptionError("Azure endpoint must not contain user credentials.")
    if port not in (None, 443):
        raise TranscriptionError("Azure endpoint must use the standard HTTPS port.")
    if not any(
        hostname.endswith(suffix) and hostname != suffix.lstrip(".")
        for suffix in _AZURE_SPEECH_HOST_SUFFIXES
    ):
        raise TranscriptionError(
            "Azure endpoint host must be an Azure Speech resource "
            "(*.cognitiveservices.azure.com) or regional Speech endpoint "
            "(*.api.cognitive.microsoft.com)."
        )
    if parsed.fragment:
        raise TranscriptionError("Azure endpoint must not contain a URL fragment.")
    path = parsed.path.rstrip("/")
    if path not in {"", _TRANSCRIBE_PATH}:
        raise TranscriptionError(
            f"Azure endpoint path must be empty or {_TRANSCRIBE_PATH}."
        )
    query_items = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if any(name != "api-version" for name, _value in query_items):
        raise TranscriptionError(
            "Azure endpoint query may contain only the api-version parameter."
        )
    if len(query_items) > 1:
        raise TranscriptionError("Azure endpoint contains duplicate query parameters.")
    netloc = hostname if port is None else f"{hostname}:{port}"
    return urllib.parse.urlunsplit(("https", netloc, path, parsed.query, ""))


def build_transcribe_url(endpoint: str) -> str:
    """Build the full ``:transcribe`` URL (with api-version) from *endpoint*."""
    base = urllib.parse.urlsplit(normalize_azure_endpoint(endpoint))
    query = base.query or urllib.parse.urlencode(
        {"api-version": AZURE_SPEECH_API_VERSION}
    )
    return base._replace(path=_TRANSCRIBE_PATH, query=query).geturl()


def _content_type_for(filename: str) -> str:
    return audio_content_type(filename)


def _silent_wav_bytes(duration_s: float = 1.0) -> bytes:
    """Return a tiny mono PCM16 WAV of silence for connection testing.

    Kept at ~1 second so the service does not reject it as too short, while
    still consuming a negligible amount of quota.
    """
    frame_count = max(1, int(AUDIO_SAMPLE_RATE * duration_s))
    return pcm16_wav_bytes(b"\x00\x00" * frame_count, AUDIO_SAMPLE_RATE)


class AzureLlmSpeechTranscriber(ProgressReporter, ITranscriber):
    """Batch transcription using Azure LLM Speech (MAI-Transcribe).

    Parameters
    ----------
    api_key : str
        Azure Speech resource key (required).
    endpoint : str
        Per-resource endpoint URL or resource name (required).
    language_mode : str
        ``"auto"`` for automatic multilingual detection, or a language code
        like ``"de"`` / ``"en"`` to send a ``locales`` hint.
    model : str
        MAI-Transcribe model id. Defaults to ``mai-transcribe-2.5``.
    """

    def __init__(
        self,
        api_key: str,
        endpoint: str = "",
        language_mode: str = DEFAULT_LANGUAGE_MODE,
        model: str = DEFAULT_AZURE_SPEECH_MODEL,
        request_timeout_s: int = 120,
        silence_gate_threshold: float = DEFAULT_SILENCE_GATE_THRESHOLD,
    ) -> None:
        ProgressReporter.__init__(self)
        # Decides whether a part of a split recording that came back empty
        # held sound (`transcribe_in_parts`).
        self._silence_gate_threshold = float(silence_gate_threshold)
        if not api_key:
            raise TranscriptionError(
                "Azure Speech key is missing. Enter your key in Settings -> Providers."
            )
        # Validate eagerly so a misconfigured endpoint fails fast and clearly.
        self._transcribe_url = build_transcribe_url(endpoint)
        self._api_key = api_key
        self._scrub = key_redactor(api_key)
        # A typed id is kept as typed (docs/agents/remote-providers.md).
        self._model = remote_model_choice("azure", model)
        self._typed_model_note = typed_model_note("azure", self._model, "Azure")
        # Needs self._model, so this must run after it is assigned above.
        self.set_language_mode(language_mode)
        self._request_timeout_s = max(5, int(request_timeout_s))

    def _normalize_language_mode(self, mode: str) -> str:
        normalized = (mode or DEFAULT_LANGUAGE_MODE).strip().lower()
        if normalized not in language_modes_for_selection("azure", self._model):
            normalized = DEFAULT_LANGUAGE_MODE
        return normalized

    # -- Request building -------------------------------------------------------

    def _azure_locale(self) -> str:
        return AZURE_LOCALE_OVERRIDES.get(self._language_mode, self._language_mode)

    def _definition(self) -> dict:
        definition: dict = {
            "enhancedMode": {
                "enabled": True,
                # A roster id goes out in the documented spelling; a typed
                # id exactly as typed.
                "model": AZURE_API_MODEL_NAMES.get(self._model, self._model),
                # Microsoft's MAI-Transcribe page (read 2026-11-25) documents
                # `modelOptions.transcribeStyle` as "verbatim" (the default:
                # fillers and false starts kept) or "clean", with an example
                # request that nests it here. Dictation wants readable text.
                "modelOptions": {"transcribeStyle": "clean"},
            }
        }
        if self._language_mode != DEFAULT_LANGUAGE_MODE:
            definition["locales"] = [self._azure_locale()]
        return definition

    def _build_request(
        self,
        audio_bytes: bytes,
        filename: str,
    ) -> urllib.request.Request:
        body, content_type = multipart_form_data(
            fields=[("definition", json.dumps(self._definition()))],
            file_field=(
                "audio",
                filename,
                audio_bytes,
                _content_type_for(filename),
            ),
        )
        req = urllib.request.Request(self._transcribe_url, data=body, method="POST")
        req.add_header("Ocp-Apim-Subscription-Key", self._api_key)
        req.add_header("Content-Type", content_type)
        return req

    # -- Batch transcription ----------------------------------------------------

    @names_a_typed_model
    def transcribe_batch(self, audio_source: AudioInput) -> str:
        return transcribe_in_parts(
            audio_source,
            self._transcribe_request,
            limit=remote_batch_part_limit("azure", self._model),
            progress_text=_UPLOAD_PROGRESS,
            raise_if_canceled=self._raise_if_batch_upload_canceled,
            silence_threshold=self._silence_gate_threshold,
        )

    @marks_model_refusal
    def _transcribe_request(self, audio_source: AudioInput, progress_text: str) -> str:
        """One `:transcribe` request, for a whole recording or one part of it."""
        try:
            if isinstance(audio_source, bytes):
                audio_bytes = bytes(audio_source)
                filename = "audio.wav"
            else:
                path = Path(audio_source)
                audio_bytes = path.read_bytes()
                filename = path.name or "audio.wav"

            req = self._build_request(audio_bytes, filename)
            self._emit_progress(progress_text)
            # The answer comes once the whole recording is transcribed, and
            # Microsoft documents only that this runs "faster than real-time":
            # the recording's own duration is the longest it can take, on top
            # of the base timeout (an hour-long part is what the 120 s alone
            # cut off). Audio whose duration cannot be read keeps the base.
            timeout = self._request_timeout_s + wav_seconds(audio_source)
            self._raise_if_batch_upload_canceled()
            with open_request(
                req,
                timeout=timeout,
                provider_name="Azure LLM Speech",
                check_upload=self._raise_if_batch_upload_canceled,
            ) as resp:
                return self._parse_transcript(resp.read())
        except FileNotFoundError as exc:
            raise TranscriptionError(
                "Azure transcription failed: missing file path. "
                "This can happen when the input file does not exist or when "
                "TEMP/TMP points to a non-existent folder."
            ) from exc
        except (TranscriptionCanceled, TranscriptionError):
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from exc
        except Exception as exc:
            if _is_ssl_error(exc):
                raise TranscriptionError(format_ssl_error_message("Azure")) from exc
            raise TranscriptionError(f"Azure transcription failed: {exc}") from exc

    def _parse_transcript(self, payload: bytes) -> str:
        prefix = "Azure transcription failed"
        body = json_from_reply(payload, prefix=prefix, redact=self._scrub)
        if isinstance(body, dict):
            if body.get("error") is not None:
                detail = reply_error_text(body, self._scrub)
                raise TranscriptionError(
                    f"{prefix}: the answer contains an error"
                    + (f": {detail}" if detail else ".")
                )
            for field in ("combinedPhrases", "phrases"):
                phrases = body.get(field)
                if phrases is None:
                    continue
                if not isinstance(phrases, list):
                    raise TranscriptionError(f"{prefix}: invalid '{field}' array.")
                if any(
                    not isinstance(phrase, dict)
                    or not isinstance(phrase.get("text"), (str, NoneType))
                    for phrase in phrases
                ):
                    raise TranscriptionError(f"{prefix}: invalid '{field}' entry.")
            combined = body.get("combinedPhrases")
            if isinstance(combined, list) and combined:
                text = normalize_transcript_text(
                    " ".join(item.get("text") or "" for item in combined)
                )
                if text:
                    return text
            # Some responses may carry a single top-level text field.
            if isinstance(body.get("text"), str):
                return normalize_transcript_text(body["text"])
            # Microsoft documents these fields but does not specify which ones
            # it sends for silence. Any one of them can identify the result.
            if (
                isinstance(combined, list)
                or isinstance(body.get("phrases"), list)
                or type(body.get("durationMilliseconds")) is int
            ):
                return ""
        raise missing_field_error(
            body, prefix=prefix, field="combinedPhrases", redact=self._scrub
        )

    def _http_error(self, exc: urllib.error.HTTPError) -> TranscriptionError:
        detail = self._read_error_detail(exc)
        if exc.code in (401, 403):
            return TranscriptionError(
                f"Azure: Authentication failed (HTTP {exc.code}). "
                "The Speech resource key is invalid, or the key does not "
                "match the configured endpoint/region."
            )
        if exc.code == 404:
            return TranscriptionError(
                "Azure: Endpoint not found (HTTP 404). Check that the endpoint "
                "URL is correct and that the resource is in a region that "
                "supports LLM Speech."
            )
        if exc.code == 429:
            return TranscriptionError(
                "Azure: Rate limit exceeded (HTTP 429). Wait a moment and try again."
            )
        if exc.code == 400:
            hint = f" {detail}" if detail else ""
            return TranscriptionError(
                "Azure: Bad request (HTTP 400). Enhanced mode may not be "
                "supported in this region, or the audio/format is invalid."
                f"{hint}"
            )
        return TranscriptionError(
            f"Azure transcription failed (HTTP {exc.code})"
            f"{http_error_suffix(exc, self._scrub)}"
        )

    def _read_error_detail(self, exc: urllib.error.HTTPError) -> str:
        return read_http_error_detail(exc, self._scrub)

    # -- Connection test --------------------------------------------------------

    def test_connection(self) -> tuple[bool, str]:
        """Validate the endpoint + key by transcribing a short silent clip.

        A successful (empty) transcription confirms the key, endpoint, region,
        and enhanced-mode availability. Consumes a negligible amount of quota.
        """
        try:
            req = self._build_request(_silent_wav_bytes(), "connection-test.wav")
            with open_request(
                req,
                timeout=20,
                provider_name="Azure LLM Speech",
                check_upload=self._raise_if_batch_upload_canceled,
            ) as resp:
                if 200 <= resp.status < 300:
                    self._parse_transcript(resp.read())
                    return True, "Connection OK — endpoint and key are valid."
                return False, f"Unexpected response: HTTP {resp.status}."
        except urllib.error.HTTPError as exc:
            error = self._http_error(exc)
            return False, str(error)
        except TranscriptionError as exc:
            return False, self._scrub(str(exc))
        except Exception as exc:
            if _is_ssl_error(exc):
                return False, format_ssl_error_message("Azure")
            return False, self._scrub(f"Connection failed: {exc}")

    # -- Streaming stubs --------------------------------------------------------
    # Azure LLM Speech is a synchronous file-based ("fast transcription") API;
    # this app only wires it up for batch mode.

    def start_stream(self, on_partial: StreamingCallback | None = None) -> None:
        raise NotImplementedError(
            "Azure LLM Speech streaming is not implemented in this app. "
            "Use batch mode, or use an engine that streams."
        )

    def push_audio_chunk(
        self, chunk: bytes, *, block_timeout_s: float | None = None
    ) -> None:
        raise NotImplementedError("Azure LLM Speech streaming is not implemented.")

    def stop_stream(self) -> str:
        raise NotImplementedError("Azure LLM Speech streaming is not implemented.")

    def abort_stream(self) -> None:
        raise NotImplementedError("Azure LLM Speech streaming is not implemented.")
