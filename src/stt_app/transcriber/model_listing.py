"""Ask a cloud vendor which speech-to-text models it offers.

Settings' "Refresh list" and the paid release check call `list_engine_models`
for the engines of `config.REMOTE_MODEL_LIST_ENGINES`, only when the user
asks: nothing here polls, and nothing selects a model. Each vendor's
endpoint, authentication and the rule that keeps its speech-to-text models
were read in the vendor's documentation on 2026-12-07; the URLs and findings
are in docs/agents/remote-providers.md ("Model lists per vendor").

Where the listing marks a speech-to-text model in its own fields, that field
decides (Deepgram's `stt` array, Mistral's `capabilities.audio_transcription`,
Soniox's `transcription_mode`). OpenAI, Groq and Meta document no such field
and no naming rule; their lists hold every model of the account, chat models
included, so the rule there is a name pattern taken from the ids their own
speech-to-text pages name (`_openai_pick`, `_groq_pick`, `_meta_pick`). The custom endpoint and
OpenRouter list through their own transcriber (`settings_store.
LISTED_MODEL_ENGINES`).
"""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from ..config import (
    ENGINE_LABELS,
    SONIOX_API_HOSTS,
    normalize_soniox_region,
)
from ..ssl_utils import is_ssl_error
from ._http_utils import (
    format_ssl_error_message,
    html_error_page,
    http_error_suffix,
    json_from_reply,
    key_redactor,
    missing_field_error,
    open_request,
)
from .base import TranscriptionError
from .meta_provider import META_API_BASE
from .mistral_provider import MISTRAL_API_BASE
from .openai_provider import OPENAI_API_BASE

# The bounds of the custom endpoint's list (`custom_endpoint_provider`): a
# model list is a few kilobytes; anything near 2 MB is not one.
LIST_TIMEOUT_S = 15.0
LIST_MAX_BYTES = 2_000_000


@dataclass(frozen=True)
class _Listing:
    url: Callable[[str], str]
    auth_scheme: str
    # The JSON member holding the list; "" for a bare list.
    member: str
    # (entry) -> the id to offer, or "" to skip the entry.
    pick: Callable[[dict], str]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _openai_pick(entry: dict) -> str:
    # OpenAI's speech-to-text guide names `gpt-transcribe` and the
    # `whisper-1` / `gpt-4o-*-transcribe` ids; `gpt-live-transcribe` and the
    # realtime models answer only in a realtime session, not on the
    # transcription endpoint this app calls.
    model_id = _text(entry.get("id"))
    lowered = model_id.lower()
    if not re.search(r"transcribe|whisper", lowered):
        return ""
    if re.search(r"realtime|(^|-)live(-|$)", lowered):
        return ""
    return model_id


def _groq_pick(entry: dict) -> str:
    # Groq's speech-to-text page names only `whisper-*` ids; an entry the
    # list marks inactive is not offered.
    model_id = _text(entry.get("id"))
    if entry.get("active") is False or "whisper" not in model_id.lower():
        return ""
    return model_id


def _meta_pick(entry: dict) -> str:
    # Meta's speech-to-text page names `muse-voice-transcribe-1.0`.
    model_id = _text(entry.get("id"))
    return model_id if "transcribe" in model_id.lower() else ""


def _deepgram_pick(entry: dict) -> str:
    # Every entry of the `stt` array is a speech-to-text model; `canonical_name`
    # is the full model name (`nova-3-general` beside a `name` of `general`).
    # One the list marks as not for pre-recorded audio is skipped: the app
    # sends the model in batch requests.
    if entry.get("batch") is False:
        return ""
    return _text(entry.get("canonical_name")) or _text(entry.get("name"))


def _mistral_pick(entry: dict) -> str:
    capabilities = entry.get("capabilities")
    if not isinstance(capabilities, dict):
        return ""
    if capabilities.get("audio_transcription") is not True:
        return ""
    # A model with a deprecation date is on its way out: not offered as new.
    if entry.get("deprecation"):
        return ""
    return _text(entry.get("id"))


def _soniox_pick(entry: dict) -> str:
    # Every Soniox model transcribes; `async` is the file API the app's batch
    # requests use (`real_time` models are the WebSocket's). An alias points
    # at a model the list holds under its own id.
    if entry.get("transcription_mode") != "async" or entry.get("aliased_model_id"):
        return ""
    return _text(entry.get("id"))


_LISTINGS: dict[str, _Listing] = {
    "openai": _Listing(
        lambda _region: f"{OPENAI_API_BASE}/models", "Bearer", "data", _openai_pick
    ),
    "groq": _Listing(
        lambda _region: "https://api.groq.com/openai/v1/models",
        "Bearer",
        "data",
        _groq_pick,
    ),
    # The global host for every region: Deepgram's regional-endpoints page
    # lists no `/v1/models` on `api.eu.deepgram.com`, and its keys are the
    # same in every region. Only the key goes there, never audio.
    "deepgram": _Listing(
        lambda _region: "https://api.deepgram.com/v1/models",
        "Token",
        "stt",
        _deepgram_pick,
    ),
    "mistral": _Listing(
        lambda _region: f"{MISTRAL_API_BASE}/models", "Bearer", "data", _mistral_pick
    ),
    "meta": _Listing(
        lambda _region: f"{META_API_BASE}/models", "Bearer", "data", _meta_pick
    ),
    # A Soniox key works in its own region's project only.
    "soniox": _Listing(
        lambda region: (
            f"https://{SONIOX_API_HOSTS[normalize_soniox_region(region)]}/v1/models"
        ),
        "Bearer",
        "models",
        _soniox_pick,
    ),
}


def list_engine_models(
    engine: str, api_key: str, *, region: str = ""
) -> tuple[str, ...]:
    """The speech-to-text model ids ``engine``'s vendor lists for this key.

    In the vendor's order, without repeats. Raises `TranscriptionError` with
    a sentence for the user (the key scrubbed from it) when the list cannot
    be read; an empty tuple is a list without a speech-to-text model.
    """
    listing = _LISTINGS.get(engine)
    if listing is None:
        raise ValueError(f"{engine!r} has no model list")
    label = ENGINE_LABELS[engine]
    key = str(api_key or "").strip()
    if not key:
        raise TranscriptionError(
            f"{label}: the model list needs the API key; enter it on the "
            "Providers tab first."
        )
    redact = key_redactor(key)
    prefix = f"{label} model list"
    request = urllib.request.Request(listing.url(region), method="GET")
    request.add_header("Authorization", f"{listing.auth_scheme} {key}")
    request.add_header("Accept", "application/json")
    try:
        with open_request(
            request,
            timeout=LIST_TIMEOUT_S,
            provider_name=label,
            max_response_bytes=LIST_MAX_BYTES + 1,
        ) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        # The errors below are not chained (`from None`): a traceback in the
        # log would print the raw exception, whose reason is the server's text,
        # key included. The certificate failure holds no such text.
        page = html_error_page(exc, redact)
        if page:
            # A web page instead of the vendor's JSON is a proxy's or a
            # firewall's answer, whatever its status: named before any
            # sentence that would blame the key.
            raise TranscriptionError(
                f"{prefix}: a proxy or firewall answered instead of {label} "
                f"(HTTP {exc.code}, {page}). Ask whoever runs the network to let "
                f"this app reach {urllib.parse.urlsplit(request.full_url).hostname}."
            ) from None
        if exc.code in (401, 403):
            raise TranscriptionError(
                f"{prefix}: the API key was refused (HTTP {exc.code})."
            ) from None
        raise TranscriptionError(
            f"{prefix} failed (HTTP {exc.code}){http_error_suffix(exc, redact)}"
        ) from None
    except TranscriptionError:
        raise
    except Exception as exc:
        if is_ssl_error(exc):
            raise TranscriptionError(format_ssl_error_message(label)) from exc
        raise TranscriptionError(
            redact(f"{prefix}: could not reach {label}: {exc}")
        ) from None
    if len(payload) > LIST_MAX_BYTES:
        raise TranscriptionError(
            f"{prefix}: the answer is larger than {LIST_MAX_BYTES // 1_000_000} MB, "
            "which no model list is."
        )
    body = json_from_reply(payload, prefix=prefix, redact=redact)
    # A bare list is read too: Mistral's reference shows `{"object": "list",
    # "data": [...]}` in its schema and a bare array in its example.
    entries = body.get(listing.member) if isinstance(body, dict) else body
    if not isinstance(entries, list):
        raise missing_field_error(
            body, prefix=prefix, field=listing.member, redact=redact
        )
    ids = (listing.pick(entry) for entry in entries if isinstance(entry, dict))
    return tuple(dict.fromkeys(model_id for model_id in ids if model_id))
