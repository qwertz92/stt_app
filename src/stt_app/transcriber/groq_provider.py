"""Groq remote transcription provider.

Batch transcription via the Groq Python SDK.
Requires: pip install groq
API key stored via keyring (settings_dialog / secret_store).

Supported models: whisper-large-v3, whisper-large-v3-turbo.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from ..app_paths import temp_audio_dir
from ..config import (
    DEFAULT_CUSTOM_VOCABULARY,
    DEFAULT_GROQ_MODEL,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    DOC_SSL_PROXY_PATH,
    language_modes_for_selection,
    parse_custom_vocabulary,
    remote_batch_part_limit,
    remote_model_choice,
)
from ..ssl_utils import create_ssl_context
from ..ssl_utils import is_ssl_error as _is_ssl_error
from ._audio_parts import transcribe_in_parts
from ._http_utils import (
    errors_scrubbed,
    is_markup_page,
    is_page_instead_of_text,
    key_redactor,
    missing_field_error,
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

_UPLOAD_PROGRESS = "Uploading audio to Groq and waiting for transcription..."


def _default_groq():
    """Lazy import to avoid hard dependency at module level."""
    try:
        from groq import Groq  # type: ignore

        return Groq
    except ImportError:
        raise TranscriptionError(
            "The 'groq' package is not installed. "
            "Install it with: pip install groq  "
            "(or: uv add groq)"
        ) from None


class GroqTranscriber(ProgressReporter, ITranscriber):
    """Batch transcription using Groq's audio transcription API.

    Parameters
    ----------
    api_key : str
        Groq API key (required).
    language_mode : str
        ``"auto"`` for automatic language detection,
        or a language code like ``"de"`` / ``"en"``.
    model : str
        Groq whisper model name.  Defaults to ``whisper-large-v3-turbo``.
    groq_client_class :
        Injected ``Groq`` class (for testing).
    """

    def __init__(
        self,
        api_key: str,
        language_mode: str = "auto",
        model: str = DEFAULT_GROQ_MODEL,
        *,
        groq_client_class=None,
        custom_vocabulary: str = DEFAULT_CUSTOM_VOCABULARY,
        silence_gate_threshold: float = DEFAULT_SILENCE_GATE_THRESHOLD,
    ) -> None:
        ProgressReporter.__init__(self)
        # Decides whether a part of a split recording that came back empty
        # held sound (`transcribe_in_parts`).
        self._silence_gate_threshold = float(silence_gate_threshold)
        if not api_key:
            raise TranscriptionError(
                "Groq API key is missing. Enter your key in Settings -> Providers."
            )
        self._api_key = api_key
        self._scrub = key_redactor(api_key)
        # A typed id is kept as typed (docs/agents/remote-providers.md).
        self._model = remote_model_choice("groq", model)
        self._typed_model_note = typed_model_note("groq", self._model, "Groq")
        # Needs self._model, so this must run after it is assigned above
        # (reordered from the model assignment's original position below it).
        self.set_language_mode(language_mode)
        self._groq_class = groq_client_class  # None → lazy import on first use
        self._client = None
        self._prompt = ", ".join(parse_custom_vocabulary(custom_vocabulary))

    def _normalize_language_mode(self, mode: str) -> str:
        normalized = (mode or "auto").strip().lower()
        if normalized not in language_modes_for_selection("groq", self._model):
            normalized = "auto"
        return normalized

    def _get_groq_class(self):
        if self._groq_class is None:
            self._groq_class = _default_groq()
        return self._groq_class

    def _build_client(self):
        """Create the SDK client with one attempt at each audio upload."""
        cls = self._get_groq_class()
        from groq import DefaultHttpxClient

        from ._sdk_http_deadline import SDKDeadlineTransport

        # Keep the SDK's per-operation timeouts. Its read timeout also limits
        # the whole request. Apply REQUESTS_CA_BUNDLE through our CA helper.
        verify = create_ssl_context() or True
        http_client = DefaultHttpxClient(
            follow_redirects=False,
            verify=verify,
            transport=SDKDeadlineTransport(
                "Groq",
                verify=verify,
                default_timeout=60,
                check_upload_canceled=lambda _request: (
                    self._raise_if_batch_upload_canceled()
                ),
            ),
        )
        # A failed response can arrive after the service accepted the audio.
        return cls(
            api_key=self._api_key,
            base_url="https://api.groq.com",
            http_client=http_client,
            max_retries=0,
        )

    def _get_client(self):
        if self._client is None:
            self._client = self._build_client()
        return self._client

    def close(self) -> None:
        client = self._client
        self._client = None
        closer = getattr(client, "close", None)
        if callable(closer):
            closer()

    @names_a_typed_model
    def transcribe_batch(self, audio_source: AudioInput) -> str:
        """Transcribe audio via Groq batch API.

        Accepts WAV bytes, a file path, or a Path object. A recording past the
        per-file limit goes out in parts (`transcribe_in_parts`).
        """
        with errors_scrubbed(self._scrub):
            return transcribe_in_parts(
                audio_source,
                self._transcribe_request,
                limit=remote_batch_part_limit("groq", self._model),
                progress_text=_UPLOAD_PROGRESS,
                raise_if_canceled=self._raise_if_batch_upload_canceled,
                silence_threshold=self._silence_gate_threshold,
            )

    @marks_model_refusal
    def _transcribe_request(self, audio_source: AudioInput, progress_text: str) -> str:
        """One transcription call, for a whole recording or one part of it."""
        client = self._get_client()

        temp_path: Path | None = None
        try:
            if isinstance(audio_source, bytes):
                # Write WAV bytes to a temp file for the SDK.
                with tempfile.NamedTemporaryFile(
                    suffix=".wav",
                    delete=False,
                    dir=str(temp_audio_dir()),
                ) as handle:
                    # The path is claimed before the write, not after: the
                    # file already exists once `NamedTemporaryFile` returns,
                    # so a write that fails (a full disk, a quota) left
                    # `temp_path` None and the cleanup below skipped a real
                    # file -- once per failed dictation, in %TEMP%, forever.
                    temp_path = Path(handle.name)
                    handle.write(audio_source)
                file_path = str(temp_path)
            else:
                file_path = str(audio_source)

            kwargs: dict = {
                "model": self._model,
                "temperature": 0.0,
                "response_format": "text",
            }

            if self._language_mode != "auto":
                kwargs["language"] = self._language_mode
            if self._prompt:
                kwargs["prompt"] = self._prompt

            with open(file_path, "rb") as audio_file:
                kwargs["file"] = (Path(file_path).name, audio_file)
                self._emit_progress(progress_text)
                self._raise_if_batch_upload_canceled()
                transcription = client.audio.transcriptions.create(**kwargs)

            # response_format="text" returns a string directly.
            if isinstance(transcription, str):
                if is_page_instead_of_text(transcription.encode("utf-8")):
                    raise TranscriptionError(
                        "Groq: an HTML page came instead of the transcript -- "
                        "typically a proxy's sign-in or block page."
                    )
                return transcription.strip()

            # Fallback: object with .text attribute (json response format).
            text = getattr(transcription, "text", None)
            if not isinstance(text, str):
                # A 200 answer without a transcript (a gateway's `{"error":
                # ...}`) is not "no speech": read as "", the user saw silence.
                dump = getattr(transcription, "model_dump", None)
                parsed = dump() if callable(dump) else transcription
                raise missing_field_error(
                    parsed,
                    prefix="Groq transcription failed",
                    field="text",
                    redact=self._scrub,
                )
            return text.strip()

        except (TranscriptionCanceled, TranscriptionError):
            raise
        except FileNotFoundError as exc:
            raise TranscriptionError(
                "Groq transcription failed: missing file path. "
                "This can happen when the input file does not exist or when "
                "TEMP/TMP points to a non-existent folder."
            ) from exc
        except Exception as exc:
            # The SDK wraps transport exceptions in APIConnectionError.
            if isinstance(exc.__cause__, TranscriptionCanceled):
                raise exc.__cause__ from None
            if _is_ssl_error(exc):
                raise TranscriptionError(
                    "Groq: SSL certificate verification failed "
                    "(likely a corporate proxy such as Zscaler). "
                    "Set SSL_CERT_FILE or REQUESTS_CA_BUNDLE to your "
                    f"corporate CA .pem, or switch to the local provider. "
                    f"See {DOC_SSL_PROXY_PATH} for details."
                ) from exc
            # Surface authentication and rate-limit errors clearly.
            exc_type = type(exc).__name__
            if "AuthenticationError" in exc_type:
                raise TranscriptionError(
                    "Groq: Authentication failed — the API key is invalid or expired."
                ) from exc
            if "RateLimitError" in exc_type:
                raise TranscriptionError(
                    "Groq: Rate limit exceeded. Wait a moment and try again, "
                    "or upgrade your Groq plan."
                ) from exc
            raise TranscriptionError(f"Groq transcription failed: {exc}") from exc
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    # -- Connection test --------------------------------------------------------

    def test_connection(self) -> tuple[bool, str]:
        """Test API connectivity and key validity.

        Returns ``(success, message)`` where *success* is ``True`` when the
        key is accepted by the Groq API.
        """
        try:
            client = self._get_client()
            # List available models to verify key.
            models = client.models.list()
            if isinstance(models, str) and is_markup_page(models.encode("utf-8")):
                return False, "Groq returned an HTML page instead of the model list."
            entries = getattr(models, "data", None)
            if getattr(models, "object", None) != "list" or not isinstance(
                entries, list
            ):
                return False, "Groq did not return a model list."
            model_ids = [getattr(entry, "id", None) for entry in entries]
            if any(
                not isinstance(model_id, str) or not model_id.strip()
                for model_id in model_ids
            ):
                return False, "Groq returned a model list with an invalid entry."
            whisper_found = any("whisper" in mid for mid in model_ids)
            if whisper_found:
                return True, "Connection OK — API key is valid."
            return True, "Connection OK — API key is valid (no whisper models listed)."
        except Exception as exc:
            if _is_ssl_error(exc):
                return False, (
                    "SSL certificate verification failed — likely a "
                    "corporate proxy (Zscaler). Set SSL_CERT_FILE or "
                    "REQUESTS_CA_BUNDLE to your corporate CA .pem file. "
                    f"See {DOC_SSL_PROXY_PATH} for details."
                )
            exc_type = type(exc).__name__
            if "AuthenticationError" in exc_type:
                return False, (
                    "Authentication failed — the API key is invalid or expired."
                )
            return False, self._scrub(f"Connection failed: {exc}")

    # -- Streaming stubs --------------------------------------------------------

    def start_stream(self, on_partial: StreamingCallback | None = None) -> None:
        raise NotImplementedError(
            "Groq streaming is not yet implemented. "
            "Use batch mode, or use an engine that streams."
        )

    def push_audio_chunk(
        self, chunk: bytes, *, block_timeout_s: float | None = None
    ) -> None:
        raise NotImplementedError("Groq streaming is not yet implemented.")

    def stop_stream(self) -> str:
        raise NotImplementedError("Groq streaming is not yet implemented.")

    def abort_stream(self) -> None:
        raise NotImplementedError("Groq streaming is not yet implemented.")
