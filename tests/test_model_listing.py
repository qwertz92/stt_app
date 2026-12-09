"""Each vendor's model list is read the way its documentation describes it.

The bodies below follow the shapes in the vendors' documentation, read
2026-12-07 (docs/agents/remote-providers.md, "Model lists per vendor"); none
of them was seen live. A fake `open_request` answers; nothing reaches the
network.
"""

from __future__ import annotations

import dataclasses
import json
import threading
import traceback
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from _rest_fakes import fake_response, http_error, json_response

from stt_app.config import REMOTE_MODEL_LIST_ENGINES
from stt_app.settings_store import SettingsStore
from stt_app.transcriber import model_listing
from stt_app.transcriber.base import TranscriptionError
from stt_app.transcriber.model_listing import list_engine_models

KEY = "sk-secret-listing-key-123"

_BODIES = {
    "openai": {
        "object": "list",
        "data": [
            {"id": "gpt-5", "object": "model", "owned_by": "openai"},
            {"id": "gpt-transcribe", "object": "model"},
            {"id": "gpt-transcribe-2", "object": "model"},
            {"id": "gpt-live-transcribe", "object": "model"},
            {"id": "gpt-realtime-whisper", "object": "model"},
            {"id": "whisper-1", "object": "model"},
            {"id": "tts-1", "object": "model"},
        ],
    },
    "groq": {
        "object": "list",
        "data": [
            {"id": "llama-4", "active": True},
            {"id": "whisper-large-v3", "active": True},
            {"id": "whisper-large-v4", "active": True},
            {"id": "distil-whisper-large-v3-en", "active": False},
        ],
    },
    "deepgram": {
        "stt": [
            {"name": "nova-3", "canonical_name": "nova-3", "batch": True},
            {"name": "general", "canonical_name": "nova-3-general", "batch": True},
            {"name": "nova-4", "canonical_name": "nova-4", "batch": True},
            {"name": "flux", "canonical_name": "flux-general-en", "batch": False},
            {"name": "nova-3", "canonical_name": "nova-3", "batch": True},
        ],
        "tts": [{"name": "zeus", "canonical_name": "aura-2-zeus-en"}],
    },
    "mistral": {
        "object": "list",
        "data": [
            {"id": "mistral-large-3", "capabilities": {"completion_chat": True}},
            {
                "id": "voxtral-mini-transcribe-3-0",
                "capabilities": {"audio_transcription": True},
                "deprecation": None,
            },
            {
                "id": "voxtral-mini-transcribe-4",
                "capabilities": {"audio_transcription": True},
            },
            {
                "id": "voxtral-mini-2602",
                "capabilities": {"audio_transcription": True},
                "deprecation": "2027-03-05T00:00:00Z",
            },
            {
                "id": "voxtral-mini-transcribe-realtime-3",
                "capabilities": {
                    "audio_transcription": False,
                    "audio_transcription_realtime": True,
                },
            },
        ],
    },
    "meta": {
        "object": "list",
        "data": [
            {"id": "llama-5", "object": "model"},
            {"id": "muse-voice-transcribe-1.0", "object": "model"},
            {"id": "muse-voice-transcribe-2.0", "object": "model"},
        ],
    },
    "soniox": {
        "models": [
            {
                "id": "stt-rt-v6",
                "transcription_mode": "real_time",
                "aliased_model_id": None,
            },
            {
                "id": "stt-async-v6",
                "transcription_mode": "async",
                "aliased_model_id": None,
            },
            {
                "id": "stt-async-v7",
                "transcription_mode": "async",
                "aliased_model_id": None,
            },
            {
                "id": "stt-async-preview",
                "transcription_mode": "async",
                "aliased_model_id": "stt-async-v7",
            },
        ]
    },
}

_EXPECTED = {
    "openai": ("gpt-transcribe", "gpt-transcribe-2", "whisper-1"),
    "groq": ("whisper-large-v3", "whisper-large-v4"),
    "deepgram": ("nova-3", "nova-3-general", "nova-4"),
    "mistral": ("voxtral-mini-transcribe-3-0", "voxtral-mini-transcribe-4"),
    "meta": ("muse-voice-transcribe-1.0", "muse-voice-transcribe-2.0"),
    "soniox": ("stt-async-v6", "stt-async-v7"),
}

_URLS = {
    "openai": "https://api.openai.com/v1/models",
    "groq": "https://api.groq.com/openai/v1/models",
    "deepgram": "https://api.deepgram.com/v1/models",
    "mistral": "https://api.mistral.ai/v1/models",
    "meta": "https://api.meta.ai/v1/models",
    "soniox": "https://api.soniox.com/v1/models",
}


def _answering(monkeypatch, answer):
    sent: list = []

    def fake(request, *, timeout, provider_name, max_response_bytes=None, **_kw):
        sent.append((request, timeout, max_response_bytes))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(model_listing, "open_request", fake)
    return sent


def test_every_listable_engine_has_a_listing():
    assert set(model_listing._LISTINGS) == set(REMOTE_MODEL_LIST_ENGINES)
    assert set(_BODIES) == set(REMOTE_MODEL_LIST_ENGINES)


@pytest.mark.parametrize("engine", REMOTE_MODEL_LIST_ENGINES)
def test_the_list_keeps_the_speech_to_text_models_only(monkeypatch, engine):
    sent = _answering(monkeypatch, json_response(_BODIES[engine]))

    assert list_engine_models(engine, KEY) == _EXPECTED[engine]

    request, timeout, cap = sent[0]
    assert request.full_url == _URLS[engine]
    assert request.get_method() == "GET"
    scheme = "Token" if engine == "deepgram" else "Bearer"
    assert request.get_header("Authorization") == f"{scheme} {KEY}"
    assert timeout == model_listing.LIST_TIMEOUT_S
    assert cap == model_listing.LIST_MAX_BYTES + 1


def test_mistrals_bare_array_example_is_read_too(monkeypatch):
    _answering(monkeypatch, json_response(_BODIES["mistral"]["data"]))

    assert list_engine_models("mistral", KEY) == _EXPECTED["mistral"]


def test_model_list_drops_ids_that_echo_the_request_key(monkeypatch):
    _answering(
        monkeypatch,
        json_response(
            {
                "data": [
                    {"id": f"transcribe-{KEY}-new"},
                    {"id": "safe-transcribe"},
                ],
            }
        ),
    )

    assert list_engine_models("openai", KEY) == ("safe-transcribe",)


def test_soniox_lists_from_the_selected_regions_host(monkeypatch):
    sent = _answering(monkeypatch, json_response(_BODIES["soniox"]))

    list_engine_models("soniox", KEY, region="eu")

    assert sent[0][0].full_url == "https://api.eu.soniox.com/v1/models"


def test_no_key_asks_for_it_and_sends_nothing(monkeypatch):
    sent = _answering(monkeypatch, json_response({}))

    with pytest.raises(TranscriptionError, match="needs the API key"):
        list_engine_models("openai", "  ")

    assert sent == []


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_says_so_without_the_key(monkeypatch, status):
    _answering(
        monkeypatch,
        http_error(_URLS["groq"], status, f'{{"error": "bad key {KEY}"}}'),
    )

    with pytest.raises(TranscriptionError) as raised:
        list_engine_models("groq", KEY)

    assert f"refused (HTTP {status})" in str(raised.value)
    assert KEY not in str(raised.value)


def test_another_http_error_quotes_the_vendor_without_the_key(monkeypatch):
    _answering(
        monkeypatch,
        http_error(_URLS["meta"], 500, f'{{"error": {{"message": "down {KEY}"}}}}'),
    )

    with pytest.raises(TranscriptionError) as raised:
        list_engine_models("meta", KEY)

    message = str(raised.value)
    assert "Meta (Muse Voice) model list failed (HTTP 500)" in message
    assert "down" in message
    assert KEY not in message


def test_a_proxy_page_is_not_a_model_list(monkeypatch):
    _answering(
        monkeypatch, fake_response("<!DOCTYPE html><html><title>Login</title></html>")
    )

    with pytest.raises(TranscriptionError, match="HTML page"):
        list_engine_models("openai", KEY)


@pytest.mark.parametrize("status", [401, 403, 407, 429])
@pytest.mark.parametrize(
    "page",
    [
        "<html><head><title>Blocked</title></head><body>x</body></html>",
        "<!-- proxy --><html><head><title>Blocked</title></head></html>",
    ],
    ids=["plain", "comment-first"],
)
def test_a_proxy_page_is_named_before_the_key_is_blamed(monkeypatch, status, page):
    """Behind a company proxy that blocks the vendor's host the 401/403 is the
    proxy's, and "the API key was refused" would send the user to the key."""
    _answering(monkeypatch, http_error(_URLS["groq"], status, page))

    with pytest.raises(TranscriptionError) as raised:
        list_engine_models("groq", KEY)

    message = str(raised.value)
    assert message.startswith(
        f"Groq model list: a proxy or firewall answered instead of Groq (HTTP {status}"
    )
    assert '"Blocked"' in message
    assert "refused" not in message


@pytest.mark.parametrize("status", [500, 502, 503, 522])
def test_a_web_page_on_a_5xx_says_the_service_may_be_down(monkeypatch, status):
    page = "<html><head><title>Bad Gateway</title></head><body>x</body></html>"
    _answering(monkeypatch, http_error(_URLS["groq"], status, page))

    with pytest.raises(TranscriptionError) as raised:
        list_engine_models("groq", KEY)

    message = str(raised.value)
    assert message.startswith(
        "Groq model list: Groq or something in front of it answered with a web page "
        f'(HTTP {status}, an HTML page titled "Bad Gateway").'
    )
    assert "try again later" in message
    assert "api.groq.com" in message
    assert "proxy or firewall" not in message


def test_an_answer_without_the_list_names_what_it_holds(monkeypatch):
    _answering(monkeypatch, json_response({"tts": []}))

    with pytest.raises(TranscriptionError, match="no 'stt' field"):
        list_engine_models("deepgram", KEY)


def test_a_member_name_echoing_the_key_is_not_quoted(monkeypatch):
    # The member names are named in the error, and the release check prints
    # that error: a reply keyed by the key must not carry it there.
    _answering(monkeypatch, json_response({KEY: 1}))

    with pytest.raises(TranscriptionError) as raised:
        list_engine_models("deepgram", KEY)

    assert "no 'stt' field" in str(raised.value)
    assert KEY not in str(raised.value)


def test_an_oversized_answer_is_refused(monkeypatch):
    _answering(monkeypatch, fake_response(b" " * (model_listing.LIST_MAX_BYTES + 1)))

    with pytest.raises(TranscriptionError, match="larger than 2 MB"):
        list_engine_models("mistral", KEY)


def test_a_connection_failure_is_a_sentence_without_the_key(monkeypatch):
    _answering(monkeypatch, OSError(f"connection reset while sending {KEY}"))

    with pytest.raises(TranscriptionError) as raised:
        list_engine_models("soniox", KEY)

    assert "could not reach Soniox" in str(raised.value)
    assert KEY not in str(raised.value)


@pytest.mark.parametrize("status", [400, 401])
def test_a_logged_traceback_does_not_carry_the_key_of_the_chained_error(
    monkeypatch, status
):
    """A real round trip through `open_request` to a loopback server whose
    status line echoes the key: the HTTPError the message is chained from
    carries the standard phrase of the status, so `logger.exception` prints
    no text the server chose."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status, f"Bad key {KEY}")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1/models"
    listing = model_listing._LISTINGS["groq"]
    monkeypatch.setitem(
        model_listing._LISTINGS,
        "groq",
        dataclasses.replace(listing, url=lambda _r: url),
    )
    try:
        with pytest.raises(TranscriptionError) as raised:
            list_engine_models("groq", KEY)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    assert isinstance(raised.value.__cause__, urllib.error.HTTPError)
    assert KEY not in str(raised.value)
    assert KEY not in "".join(traceback.format_exception(raised.value))


def test_an_engine_without_a_list_is_a_programming_error():
    with pytest.raises(ValueError):
        list_engine_models("assemblyai", KEY)


# --- What a Refresh returned is stored per engine ----------------------------


def test_the_stored_lists_round_trip_and_drop_what_does_not_fit(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "discovered_models": {
                    "groq": [" whisper-large-v4 ", "whisper-large-v4", "", 7],
                    # No vendor list: an entry here could not have come from
                    # a Refresh and is not offered.
                    "assemblyai": ["universal-9"],
                    "soniox": "stt-async-v7",
                    "mistral": [],
                }
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()

    assert settings.discovered_models == {"groq": ("whisper-large-v4",)}
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["discovered_models"] == {"groq": ["whisper-large-v4"]}
    assert SettingsStore(path).load().discovered_models == settings.discovered_models
