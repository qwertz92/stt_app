"""Google Gemini 3.5 Transcribe batch provider: the request it sends and how it
reads the answer, against a fake `open_request` and, for the wire itself, a
local HTTP server on 127.0.0.1. Nothing here reaches the network.

The answer shapes are the ones Google returned live on 2026-12-08
(docs/agents/remote-providers.md, "Google Gemini").
"""

from __future__ import annotations

import base64
import io
import json
import threading
import time
import traceback
import urllib.error
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest
from _rest_fakes import (
    fake_response,
    http_error,
    json_response,
    raw_answer_server,
    wav_seconds,
)

from stt_app import config
from stt_app.config import (
    DEFAULT_GEMINI_MODEL,
    ENGINE_LABELS,
    GEMINI_LANGUAGE_CODES,
    GEMINI_LANGUAGE_MODES,
    GEMINI_MODELS,
    STREAMING_ENGINES,
    VALID_ENGINES,
    VALID_LANGUAGE_MODES,
    language_modes_for_selection,
    remote_batch_part_limit,
    supports_custom_vocabulary,
)
from stt_app.transcriber import gemini_provider as provider_module
from stt_app.transcriber.base import (
    RECEIVED_BEFORE_FAILURE,
    TranscriptionCanceled,
    TranscriptionError,
)
from stt_app.transcriber.gemini_provider import GeminiTranscriber

_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
_KEY = "AIzaSy-gemini-secret-key-123"


def _interaction(*texts: str, status: str = "completed") -> dict:
    """An Interaction as Google answered it live (store: false, so no id)."""
    return {
        "status": status,
        "usage": {"total_tokens": 118},
        "created": "2026-12-08T04:58:53Z",
        "updated": "2026-12-08T04:58:53Z",
        "service_tier": "standard",
        "steps": [
            {
                "content": [{"text": text, "type": "text"} for text in texts],
                "type": "model_output",
            }
        ],
        "object": "interaction",
        "model": "gemini-3.5-transcribe",
    }


# Google's answer to a key it does not know, as the Interactions route sent
# it on 2026-12-08: HTTP 400, the error object wrapped in a one-element list.
_INVALID_KEY_BODY = json.dumps(
    [
        {
            "error": {
                "code": 400,
                "message": "API key not valid. Please pass a valid API key.",
                "status": "INVALID_ARGUMENT",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": "API_KEY_INVALID",
                    }
                ],
            }
        }
    ]
)


class _Recorder:
    def __init__(self, answer=None):
        self.answer = (
            answer
            if answer is not None
            else json_response(_interaction(" Hallo Welt. "))
        )
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout=None, context=None, **_kwargs):
        self.requests.append(request)
        self.timeouts.append(timeout)
        answer = self.answer(request) if callable(self.answer) else self.answer
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def recorder(monkeypatch):
    fake = _Recorder()
    monkeypatch.setattr(provider_module, "open_request", fake)
    return fake


def _body(request) -> dict:
    return json.loads(request.data.decode("utf-8"))


def _sent_wav(request) -> bytes:
    (block,) = _body(request)["input"]
    return base64.b64decode(block["data"])


def _config(request) -> dict:
    return _body(request)["generation_config"]["transcription_config"]


def _wav(seconds: float, *, rate: int, channels: int = 1) -> bytes:
    frames = int(seconds * rate)
    tone = (np.sin(np.arange(frames) / 12.0) * 6000.0).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.repeat(tone, channels).tobytes())
    return buffer.getvalue()


def _format_of(wav: bytes) -> tuple[int, int, int, float]:
    with wave.open(io.BytesIO(wav), "rb") as handle:
        return (
            handle.getnchannels(),
            handle.getsampwidth(),
            handle.getframerate(),
            handle.getnframes() / handle.getframerate(),
        )


# --- the request -------------------------------------------------------------


def test_a_recording_is_sent_inline_as_base64_with_the_key_in_a_header(recorder):
    audio = wav_seconds(1.0)
    text = GeminiTranscriber(_KEY).transcribe_batch(audio)

    assert text == "Hallo Welt."
    (request,) = recorder.requests
    assert request.full_url == _URL
    assert request.get_method() == "POST"
    assert request.get_header("X-goog-api-key") == _KEY
    assert request.get_header("Authorization") is None
    assert request.get_header("Content-type") == "application/json"
    assert _body(request) == {
        "model": DEFAULT_GEMINI_MODEL,
        "input": [
            {
                "type": "audio",
                "data": base64.b64encode(audio).decode("ascii"),
                "mime_type": "audio/wav",
            }
        ],
        "store": False,
        "generation_config": {"transcription_config": {"mode": "verbatim"}},
    }
    # The app's 16 kHz mono 16-bit recording goes out byte for byte.
    assert _sent_wav(request) == audio


def test_the_one_model_is_the_documented_id():
    assert GEMINI_MODELS == ("gemini-3.5-transcribe",)
    assert DEFAULT_GEMINI_MODEL == "gemini-3.5-transcribe"
    assert ENGINE_LABELS["gemini"] == "Google Gemini"


def test_a_typed_model_id_is_sent_as_typed(recorder):
    GeminiTranscriber("k", model=" gemini-4-transcribe ").transcribe_batch(
        wav_seconds(1.0)
    )
    assert _body(recorder.requests[0])["model"] == "gemini-4-transcribe"


def test_the_key_never_appears_in_a_url(recorder):
    transcriber = GeminiTranscriber(_KEY)
    transcriber.transcribe_batch(wav_seconds(1.0))
    recorder.answer = json_response({"models": []})
    transcriber.test_connection()
    assert len(recorder.requests) == 2
    for request in recorder.requests:
        assert _KEY not in request.full_url
        assert "key=" not in request.full_url


# --- language -----------------------------------------------------------------


def test_a_chosen_language_is_sent_as_its_bcp47_code_and_auto_is_not(recorder):
    GeminiTranscriber("k", language_mode="de").transcribe_batch(wav_seconds(1.0))
    GeminiTranscriber("k", language_mode="auto").transcribe_batch(wav_seconds(1.0))
    assert _config(recorder.requests[0]) == {
        "mode": "verbatim",
        "language_codes": ["de-DE"],
    }
    assert "language_codes" not in _config(recorder.requests[1])


# The table of https://aistudio.google.com/docs/transcribe.md, "Supported
# languages", read 2026-12-08 (`en-IN` is listed twice there).
_DOCUMENTED_CODES = {
    "af-ZA", "am-ET", "ar-EG", "hy-AM", "as-IN", "az-AZ", "be-BY", "bn-BD",
    "bn-IN", "bs-BA", "bg-BG", "rup-BG", "my-MM", "yue-Hant-HK", "ca-ES", "ceb",
    "km-KH", "hr-HR", "cs-CZ", "da-DK", "nl-NL", "en-GB", "en-IN", "en-US",
    "et-EE", "fa-IR", "fil-PH", "fi-FI", "fr-FR", "gl-ES", "ka-GE", "de-DE",
    "el-GR", "gu-IN", "ha-NG", "he-IL", "hi-IN", "hu-HU", "is-IS", "id-ID",
    "it-IT", "ja-JP", "jv-ID", "kea-CV", "kn-IN", "kk-KZ", "ko-KR", "ky-KG",
    "lv-LV", "ln-CD", "lt-LT", "mk-MK", "ms-MY", "ml-IN", "mt-MT",
    "cmn-Hans-CN", "mr-IN", "mn-MN", "ne-NP", "nb-NO", "or-IN", "pl-PL",
    "pt-BR", "pt-PT", "pa-IN", "pa-Guru-IN", "ro-RO", "ru-RU", "sr-RS",
    "sd-Arab-IN", "sk-SK", "sl-SI", "es-419", "es-US", "sw-KE", "sv-SE",
    "tg-TJ", "te-IN", "th-TH", "tr-TR", "uk-UA", "uz-UZ", "vi-VN",
}  # fmt: skip
# Second locales of a language the app has one code for, and Aromanian, which
# the app has no code for.
_NOT_SENT = {"bn-IN", "en-GB", "en-IN", "pt-PT", "pa-Guru-IN", "es-US", "rup-BG"}


def test_every_documented_language_is_offered_through_one_app_code():
    assert set(GEMINI_LANGUAGE_CODES.values()) == _DOCUMENTED_CODES - _NOT_SENT
    assert len(set(GEMINI_LANGUAGE_CODES.values())) == len(GEMINI_LANGUAGE_CODES)
    assert set(GEMINI_LANGUAGE_CODES) <= set(VALID_LANGUAGE_MODES)
    assert GEMINI_LANGUAGE_MODES[:3] == ("auto", "de", "en")
    assert (
        language_modes_for_selection("gemini", DEFAULT_GEMINI_MODEL)
        == GEMINI_LANGUAGE_MODES
    )


def test_a_language_google_does_not_list_is_sent_as_auto(recorder):
    # Tamil is not in Google's table.
    assert "ta" not in GEMINI_LANGUAGE_CODES
    GeminiTranscriber("k", language_mode="ta").transcribe_batch(wav_seconds(1.0))
    assert "language_codes" not in _config(recorder.requests[0])


# --- custom vocabulary --------------------------------------------------------


def test_the_vocabulary_is_the_custom_vocabulary_list(recorder):
    assert supports_custom_vocabulary("gemini", DEFAULT_GEMINI_MODEL)
    GeminiTranscriber(
        "k", custom_vocabulary="Lakkha Singh, bhajans\nKubernetes"
    ).transcribe_batch(wav_seconds(1.0))
    assert _config(recorder.requests[0])["custom_vocabulary"] == [
        "Lakkha Singh",
        "bhajans",
        "Kubernetes",
    ]


def test_no_vocabulary_sends_no_field(recorder):
    GeminiTranscriber("k", custom_vocabulary="  ").transcribe_batch(wav_seconds(1.0))
    assert "custom_vocabulary" not in _config(recorder.requests[0])


def test_the_vocabulary_is_capped_at_googles_1000_terms(recorder, monkeypatch):
    """The app's own cap (100) is below Google's; were it raised, no request
    would carry more than the documented 1,000 terms."""
    monkeypatch.setattr(config, "CUSTOM_VOCABULARY_MAX_TERMS", 5000)
    terms = "\n".join(f"term{index}" for index in range(1500))
    GeminiTranscriber("k", custom_vocabulary=terms).transcribe_batch(wav_seconds(1.0))
    sent = _config(recorder.requests[0])["custom_vocabulary"]
    assert len(sent) == 1000
    assert sent[0] == "term0"
    assert sent[-1] == "term999"


# --- the answer ---------------------------------------------------------------


def test_text_blocks_are_joined(recorder):
    recorder.answer = json_response(_interaction("Erster Satz.", " Zweiter Satz. "))
    assert GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0)) == (
        "Erster Satz. Zweiter Satz."
    )


@pytest.mark.parametrize(
    "answer",
    [
        _interaction(),
        _interaction(""),
        {"status": "completed", "steps": []},
        {"status": "completed", "steps": [{"type": "model_output", "content": []}]},
        # The API may add step and block types; what is not text is skipped.
        {"status": "completed", "steps": [{"type": "model_output"}]},
        {"status": "completed", "steps": [{"type": "model_output", "content": None}]},
        {"status": "completed", "steps": [{"type": "thought", "content": "hmm"}]},
        {
            "status": "completed",
            "steps": [
                {"type": "model_output", "content": [{"type": "refusal", "reason": "x"}]}
            ],
        },
    ],
    ids=[
        "no-blocks",
        "empty-text",
        "no-steps",
        "empty-content",
        "no-content",
        "null-content",
        "unknown-step-type",
        "unknown-block-type",
    ],
)  # fmt: skip
def test_a_completed_answer_without_text_is_silence(recorder, answer):
    recorder.answer = json_response(answer)
    assert GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0)) == ""


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        ({"status": "completed"}, "no 'steps' field"),
        ({"unexpected": "shape"}, "no 'steps' field"),
        ([1, 2], "no 'steps' field"),
        (
            {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": 5}]}]},
            "text block without text",
        ),
        (
            {"error": {"code": "invalid_request", "message": "Bad audio."}},
            "HTTP 200 with an error: Bad audio.",
        ),
    ],
    ids=["no-steps", "foreign-json", "list", "text-not-a-string", "error-object"],
)  # fmt: skip
def test_a_malformed_answer_is_an_error_not_silence(recorder, answer, says):
    recorder.answer = json_response(answer)
    with pytest.raises(TranscriptionError, match="Google Gemini") as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert says in str(caught.value)


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (
            {"status": "completed", "steps": ["unexpected"]},
            "a step that is not an object",
        ),
        (
            {"status": "completed", "steps": [{"type": "model_output"}, 5]},
            "a step that is not an object",
        ),
        (
            {"status": "completed", "steps": [{"type": "model_output", "content": "hi"}]},
            "content that is not a list",
        ),
        (
            {"status": "completed", "steps": [{"type": "model_output", "content": {}}]},
            "content that is not a list",
        ),
        (
            {"status": "completed", "steps": [{"type": "model_output", "content": ""}]},
            "content that is not a list",
        ),
        (
            {"status": "completed", "steps": [{"type": "model_output", "content": ["x"]}]},
            "a content block that is not an object",
        ),
    ],
    ids=[
        "step-is-a-string",
        "step-is-a-number",
        "content-is-a-string",
        "content-is-an-object",
        "content-is-an-empty-string",
        "block-is-a-string",
    ],
)  # fmt: skip
def test_a_completed_answer_the_parser_does_not_understand_is_an_error(
    recorder, answer, says
):
    """A step that is not an object, or a `model_output` whose `content` is
    there and is no list, was skipped and the answer read as silence: a part of a
    split recording would be dropped unseen. What the server sent is not quoted."""
    recorder.answer = json_response(answer)
    with pytest.raises(TranscriptionError, match="Google Gemini") as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert says in str(caught.value)
    assert "unexpected" not in str(caught.value)


def test_an_unreadable_step_beside_text_reports_the_text_it_found(recorder):
    """Text found beside a step the parser cannot read may be cut short: the
    error names it, as the error of an unfinished answer does, so it is not
    lost with the raise."""
    recorder.answer = json_response(
        {
            "status": "completed",
            "steps": [
                {
                    "type": "model_output",
                    "content": [{"type": "text", "text": "hello there"}],
                },
                "unexpected",
            ],
        }
    )
    with pytest.raises(TranscriptionError, match="not an object") as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert f'{RECEIVED_BEFORE_FAILURE}"hello there"' in str(caught.value)
    assert "unexpected" not in str(caught.value)


def test_a_text_block_without_text_beside_text_reports_the_text_it_found(recorder):
    """A later block that holds no string must not hide the text an earlier
    block held: the error names it, as for an unreadable step."""
    recorder.answer = json_response(
        {
            "status": "completed",
            "steps": [
                {
                    "type": "model_output",
                    "content": [
                        {"type": "text", "text": "hello there"},
                        {"type": "text", "text": 5},
                        {"type": "text", "text": "and goodbye"},
                    ],
                },
            ],
        }
    )
    with pytest.raises(TranscriptionError, match="text block without text") as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert f'{RECEIVED_BEFORE_FAILURE}"hello there and goodbye"' in str(caught.value)


def test_an_error_object_is_quoted_before_a_text_block_without_text(recorder):
    recorder.answer = json_response(
        {
            "status": "completed",
            "steps": [
                {"type": "model_output", "content": [{"type": "text", "text": 5}]}
            ],
            "error": {"code": 500, "message": "Quota exceeded"},
        }
    )
    with pytest.raises(TranscriptionError, match="Quota exceeded"):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


def test_the_error_of_an_answer_with_an_unreadable_step_is_quoted_first(recorder):
    recorder.answer = json_response(
        {
            "status": "completed",
            "steps": ["unexpected"],
            "error": {"code": 500, "message": "Quota exceeded"},
        }
    )
    with pytest.raises(TranscriptionError, match="Quota exceeded"):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


def test_an_unfinished_interaction_with_an_unreadable_step_names_its_status(recorder):
    recorder.answer = json_response({"status": "incomplete", "steps": ["unexpected"]})
    with pytest.raises(TranscriptionError, match="status 'incomplete'"):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


@pytest.mark.parametrize(
    "answer",
    [
        {"status": "completed", "error": {"code": 500}},
        {"error": {"code": 500}},
        {"error": {"code": 500, "details": [{"x": 1}]}},
    ],
    ids=["completed", "no-status", "code-and-details"],
)
def test_an_error_code_is_quoted_when_the_answer_has_no_steps_either(recorder, answer):
    recorder.answer = json_response(answer)
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert "HTTP 200 with an error: error code 500" in str(caught.value)


@pytest.mark.parametrize(
    "answer",
    [
        {"status": "completed", "error": {"code": 0}},
        {"error": None, "status": "completed"},
        {"error": {}},
    ],
    ids=["code-zero", "null-error", "empty-error"],
)
def test_an_answer_without_steps_and_without_an_error_names_its_members(
    recorder, answer
):
    recorder.answer = json_response(answer)
    with pytest.raises(TranscriptionError, match="no 'steps' field"):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


def test_an_unfinished_interaction_is_an_error_carrying_its_text(recorder):
    """`incomplete` is "completed, but contains incomplete results (e.g.
    hitting max_tokens)": pasted as a whole, the end would be lost unseen."""
    recorder.answer = json_response(_interaction("Der Anfang", status="incomplete"))
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    message = str(caught.value)
    assert "status 'incomplete'" in message
    assert '"Der Anfang"' in message


def test_a_failed_interaction_without_steps_names_its_status(recorder):
    recorder.answer = json_response({"status": "failed"})
    with pytest.raises(TranscriptionError, match="status 'failed'"):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


@pytest.mark.parametrize(
    ("error", "says"),
    [
        ({"code": 500}, "HTTP 200 with an error: error code 500"),
        ({"code": 0, "message": "Quota"}, "HTTP 200 with an error: Quota"),
        ({"code": 500, "details": [{"x": 1}]}, "error code 500"),
        ({"message": ["a"]}, "an error object without a message"),
        ({"details": [{"reason": "X"}]}, "an error object without a message"),
        ({"code": True}, "an error object without a message"),
        (["a"], "an error object without a message"),
        (5, "an error object without a message"),
        ("Quota gone", "HTTP 200 with an error: Quota gone"),
    ],
    ids=[
        "code",
        "code-zero-with-a-message",
        "code-and-details",
        "message-not-text",
        "details-only",
        "code-is-a-bool",
        "list",
        "number",
        "string",
    ],
)
def test_a_non_empty_error_in_a_completed_reply_is_an_error_without_a_message_too(
    recorder, error, says
):
    recorder.answer = json_response(
        {"status": "completed", "steps": [], "error": error}
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert says in str(caught.value)


def test_a_huge_error_code_is_shown_capped(recorder):
    recorder.answer = json_response(
        {"status": "completed", "steps": [], "error": {"code": 10**4000}}
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert str(caught.value).endswith("with an error: error code 100000000000...")
    assert len(str(caught.value)) < 200


@pytest.mark.parametrize(
    "error",
    [None, {}, "", "  ", [], {"code": 0}, {"code": 0, "message": ""}],
    ids=repr,
)
def test_an_empty_error_member_is_no_error(recorder, error):
    """`{"code": 0}` is an OK status object (google.rpc.Code 0), not a failure."""
    recorder.answer = json_response(
        {"status": "completed", "steps": [], "error": error}
    )
    assert GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0)) == ""


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (
            {
                "status": "completed",
                "steps": [],
                "error": {"code": 500, "message": "Quota exceeded"},
            },
            "HTTP 200 with an error: Quota exceeded",
        ),
        (
            {"status": "failed", "error": {"code": 500, "message": "Decode failed"}},
            "status 'failed'",
        ),
        (
            {
                "status": "failed",
                "steps": [],
                "error": {"code": 500, "message": "Decode failed"},
            },
            "Decode failed",
        ),
    ],
    ids=["completed-with-error", "failed-without-steps", "failed-with-steps"],
)
def test_an_error_object_in_a_200_reply_is_quoted_never_silence(recorder, answer, says):
    """A `completed` reply holding an `error` object read as silence, and a
    `failed` one dropped the object's message and named only its status."""
    recorder.answer = json_response(answer)
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert says in str(caught.value)
    if "error" in answer:
        assert answer["error"]["message"] in str(caught.value)


def test_the_error_object_of_a_200_reply_is_quoted_without_the_key(recorder):
    recorder.answer = json_response(
        {"status": "failed", "error": {"message": f"bad token {_KEY}"}}
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber(_KEY).transcribe_batch(wav_seconds(1.0))
    assert _KEY not in str(caught.value)
    assert "bad token [hidden]" in str(caught.value)


def test_an_html_page_is_never_a_transcript(recorder):
    recorder.answer = fake_response(
        "<!DOCTYPE html><html><head><title>Sign in</title></head></html>"
    )
    with pytest.raises(TranscriptionError, match="HTML page"):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


def test_a_plain_text_answer_is_an_error_naming_it(recorder):
    recorder.answer = fake_response("Internal Server Error")
    with pytest.raises(TranscriptionError, match=r"not JSON.*Internal Server Error"):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


# --- errors -------------------------------------------------------------------


def test_an_invalid_key_says_so_in_googles_words_without_the_key(recorder):
    recorder.answer = http_error(_URL, 400, _INVALID_KEY_BODY)
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber(_KEY).transcribe_batch(wav_seconds(1.0))
    assert str(caught.value) == (
        "Google Gemini: the API key was refused (HTTP 400): API key not valid. "
        "Please pass a valid API key."
    )


@pytest.mark.parametrize(
    ("status", "body", "says"),
    [
        (401, '{"error": {"code": "authentication", "message": "x"}}', "Authentication failed (HTTP 401). The API key is invalid or expired."),
        (402, '{"error": {"code": "payment_required", "message": "Your Prepay credit balance is depleted."}}', "prepaid credit is used up (HTTP 402): Your Prepay credit"),
        (403, '{"error": {"code": "permission_denied", "message": "Project restricted."}}', "restricted (HTTP 403): Project restricted."),
        (429, '{"error":{"message":"Rate limit exceeded for model gemini-3.5-transcribe (limit: 3 requests per minute on Free Tier). Please retry in 33s or upgrade your tier at https://ai.dev/rate-limit.","code":"too_many_requests"}}', "rate limit or quota exceeded (HTTP 429): Rate limit exceeded for model gemini-3.5-transcribe (limit: 3 requests per minute on Free Tier). Please retry in 33s"),
        (400, '{"error": {"code": "invalid_request", "message": "Unsupported audio."}}', "transcription failed (HTTP 400): Unsupported audio."),
        (500, '{"error": {"code": "api_error", "message": "Internal error."}}', "transcription failed (HTTP 500): Internal error."),
        (503, '{"error": {"code": "service_unavailable", "message": "Overloaded."}}', "transcription failed (HTTP 503): Overloaded."),
        (504, '{"error": {"code": "deadline_exceeded", "message": "Deadline."}}', "transcription failed (HTTP 504): Deadline."),
    ],
    ids=["401", "402", "403", "429-free-tier-live", "400", "500", "503", "504"],
)  # fmt: skip
def test_every_documented_error_status_has_a_sentence(recorder, status, body, says):
    recorder.answer = http_error(_URL, status, body)
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert says in str(caught.value)
    assert str(caught.value).startswith("Google Gemini")


def test_an_unknown_model_names_the_typed_id(recorder):
    # Google's live answer to an id it does not have (2026-12-08).
    recorder.answer = http_error(
        _URL,
        404,
        '{"error":{"message":"Model \'gemini-9-transcribe\' not found. Did you mean '
        "'gemini-3.5-transcribe'? Please verify the model name against the "
        'supported list: https://ai.google.dev/gemini-api/docs/models","code":'
        '"not_found"}}',
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k", model="gemini-9-transcribe").transcribe_batch(
            wav_seconds(1.0)
        )
    message = str(caught.value)
    assert "HTTP 404" in message
    assert "Did you mean 'gemini-3.5-transcribe'" in message
    assert "The model id 'gemini-9-transcribe' is not one this app version" in message


def test_an_error_body_that_echoes_the_key_does_not_show_it(recorder):
    recorder.answer = http_error(
        _URL, 400, json.dumps([{"error": {"message": f"bad token {_KEY}"}}])
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber(_KEY).transcribe_batch(wav_seconds(1.0))
    assert _KEY not in str(caught.value)
    assert "bad token [hidden]" in str(caught.value)


def test_a_key_stored_with_a_blank_is_hidden_as_the_server_echoes_it(recorder):
    """The key goes out as stored; a server trims header values and echoes the
    trimmed key, which must still be hidden."""
    recorder.answer = http_error(
        _URL, 400, json.dumps([{"error": {"message": f"bad token {_KEY}"}}])
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber(f"{_KEY} ").transcribe_batch(wav_seconds(1.0))
    assert _KEY not in str(caught.value)
    assert "bad token [hidden]" in str(caught.value)
    assert recorder.requests[0].get_header("X-goog-api-key") == f"{_KEY} "


def test_a_proxy_html_error_page_is_named_not_pasted(recorder):
    recorder.answer = http_error(
        _URL,
        403,
        "<html><head><title>Access Denied</title></head><body>x</body></html>",
    )
    with pytest.raises(TranscriptionError, match=r"HTML page titled \"Access Denied\""):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


@pytest.mark.parametrize("status", [401, 403, 407, 418])
def test_a_proxy_page_leads_with_the_proxy_and_never_blames_the_key(recorder, status):
    """Behind a company proxy the block page is what the user diagnoses with:
    a web page instead of Google's JSON is named as such, with its status and
    title, and the key/model explanation of Google's own 403 is not offered."""
    page = "<html><head><title>Blocked</title></head><body>x</body></html>"
    recorder.answer = http_error(_URL, status, page)
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    message = str(caught.value)
    assert message.startswith(
        f"Google Gemini: a proxy or firewall answered instead of Google (HTTP {status}"
    )
    assert '"Blocked"' in message
    assert "key" not in message and "model" not in message

    recorder.answer = http_error(_MODELS_URL, status, page)
    ok, message = GeminiTranscriber("k").test_connection()
    assert not ok
    assert message.startswith("Google Gemini: a proxy or firewall answered instead")


@pytest.mark.parametrize("status", [500, 502, 503, 522])
def test_a_web_page_on_a_5xx_says_the_service_may_be_down(recorder, status):
    """An outage page of Google's own edge (or of the proxy in front of it) is
    not a verdict of the network: the service may be down, try later, and only
    if it stays is the network the next thing to ask about."""
    page = "<html><head><title>Bad Gateway</title></head><body>x</body></html>"
    recorder.answer = http_error(_URL, status, page)
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    message = str(caught.value)
    assert message.startswith(
        "Google Gemini: Google or something in front of it answered with a web "
        f'page (HTTP {status}, an HTML page titled "Bad Gateway").'
    )
    assert "try again later" in message
    assert "generativelanguage.googleapis.com" in message
    assert "key" not in message and "model" not in message
    assert "proxy or firewall" not in message


def test_an_error_list_in_a_200_reply_is_quoted(recorder):
    recorder.answer = json_response(
        [{"error": {"message": "quota exceeded for project"}}]
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))
    assert "quota exceeded for project" in str(caught.value)
    assert "it holds: list" not in str(caught.value)


def test_the_text_of_an_unfinished_answer_is_shown_without_the_key(recorder):
    recorder.answer = json_response(
        _interaction(f"partial {_KEY}", status="incomplete")
    )
    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber(_KEY).transcribe_batch(wav_seconds(1.0))
    assert _KEY not in str(caught.value)
    assert '"partial [hidden]"' in str(caught.value)


def test_a_connection_failure_is_a_transcription_error(recorder):
    recorder.answer = urllib.error.URLError(TimeoutError("timed out"))
    with pytest.raises(
        TranscriptionError, match=r"Google Gemini transcription failed: .*timed out"
    ):
        GeminiTranscriber("k").transcribe_batch(wav_seconds(1.0))


def test_the_timeout_covers_the_part_it_waits_for(recorder):
    """A synchronous request: the answer comes once the part is transcribed,
    so the bound grows with the part (Google gives no processing time)."""
    GeminiTranscriber("k").transcribe_batch(wav_seconds(30.0))
    assert recorder.timeouts == [pytest.approx(150.0)]


def test_a_missing_key_is_refused():
    with pytest.raises(TranscriptionError, match="API key is missing"):
        GeminiTranscriber("")


def test_gemini_is_batch_only():
    assert "gemini" in VALID_ENGINES
    assert "gemini" not in STREAMING_ENGINES
    with pytest.raises(NotImplementedError):
        GeminiTranscriber("k").start_stream()


# --- parts, imports and cancel ------------------------------------------------


def test_the_part_limit_is_inside_the_documented_one():
    limit = remote_batch_part_limit("gemini", DEFAULT_GEMINI_MODEL)
    assert limit is not None
    # "split longer recordings into chunks of 30 minutes or less".
    assert limit.seconds <= 1800.0
    # Inline data: "100 MB per request or payload"; base64 grows a third.
    assert limit.max_bytes * 4 / 3 < 100_000_000 - 1_000_000


def test_a_recording_past_30_minutes_goes_out_in_parts_within_the_limit(recorder):
    recorder.answer = json_response(_interaction("part"))
    limit = remote_batch_part_limit("gemini", DEFAULT_GEMINI_MODEL)

    text = GeminiTranscriber("k").transcribe_batch(wav_seconds(3700.0))

    assert text == "part part part"
    assert len(recorder.requests) == 3
    for request in recorder.requests:
        sent = _sent_wav(request)
        assert _format_of(sent)[3] <= limit.seconds
        assert len(sent) <= limit.max_bytes
        assert len(request.data) < 100_000_000


def test_a_cancel_between_parts_sends_no_further_part(recorder):
    transcriber = GeminiTranscriber("k")
    transcriber.set_cancel_check(lambda: len(recorder.requests) >= 1)
    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(wav_seconds(3700.0))
    assert len(recorder.requests) == 1


def test_the_silence_threshold_reaches_the_part_splitter(recorder, monkeypatch):
    seen = {}

    def fake_parts(audio, request_fn, **kwargs):
        seen.update(kwargs)
        return request_fn(audio, kwargs["progress_text"])

    monkeypatch.setattr(provider_module, "transcribe_in_parts", fake_parts)
    GeminiTranscriber("k", silence_gate_threshold=0.03).transcribe_batch(
        wav_seconds(1.0)
    )
    assert seen["silence_threshold"] == 0.03
    assert seen["limit"] == remote_batch_part_limit("gemini", DEFAULT_GEMINI_MODEL)


def test_an_import_in_another_format_is_sent_as_16_khz_mono(recorder, tmp_path):
    path = tmp_path / "talk.wav"
    path.write_bytes(_wav(2.0, rate=44_100, channels=2))

    GeminiTranscriber("k").transcribe_batch(path)

    channels, width, rate, seconds = _format_of(_sent_wav(recorder.requests[0]))
    assert (channels, width, rate) == (1, 2, 16_000)
    assert seconds == pytest.approx(2.0, abs=0.01)


def test_an_import_of_the_apps_own_format_is_sent_as_it_is(recorder, tmp_path):
    path = tmp_path / "rec.wav"
    audio = wav_seconds(1.5)
    path.write_bytes(audio)
    GeminiTranscriber("k").transcribe_batch(path)
    assert _sent_wav(recorder.requests[0]) == audio


def test_a_file_that_holds_no_audio_is_refused_before_sending(recorder, tmp_path):
    path = tmp_path / "notes.mp3"
    path.write_bytes(b"this is not audio at all" * 40)
    with pytest.raises(TranscriptionError, match="Google Gemini: Could not decode"):
        GeminiTranscriber("k").transcribe_batch(path)
    assert recorder.requests == []


def test_a_missing_file_is_a_transcription_error(recorder, tmp_path):
    with pytest.raises(TranscriptionError, match="Google Gemini transcription failed"):
        GeminiTranscriber("k").transcribe_batch(tmp_path / "gone.wav")
    assert recorder.requests == []


# --- the connection test --------------------------------------------------------


def test_the_connection_test_lists_the_models_with_the_key_in_a_header(recorder):
    recorder.answer = json_response(
        {"models": [{"name": "models/gemini-3.5-transcribe"}]}
    )
    ok, message = GeminiTranscriber(_KEY).test_connection()
    assert ok, message
    (request,) = recorder.requests
    assert request.full_url == _MODELS_URL
    assert request.get_method() == "GET"
    assert request.get_header("X-goog-api-key") == _KEY
    assert recorder.timeouts == [15]


def test_the_connection_test_reports_an_invalid_key(recorder):
    # The models route sends the object without the list around it.
    recorder.answer = http_error(
        _MODELS_URL, 400, json.dumps(json.loads(_INVALID_KEY_BODY)[0])
    )
    ok, message = GeminiTranscriber(_KEY).test_connection()
    assert not ok
    assert message == (
        "Google Gemini: the API key was refused (HTTP 400): API key not valid. "
        "Please pass a valid API key."
    )


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (fake_response("<html><title>Proxy</title></html>"), "HTML page"),
        (json_response({"unexpected": True}), "no 'models' field"),
        (urllib.error.URLError(ConnectionRefusedError(10061, "refused")), "Connection failed"),
    ],
    ids=["proxy-page", "foreign-json", "refused"],
)  # fmt: skip
def test_the_connection_test_fails_for_anything_but_a_model_list(
    recorder, answer, says
):
    recorder.answer = answer
    ok, message = GeminiTranscriber("k").test_connection()
    assert not ok
    assert says in message


@pytest.mark.parametrize(
    ("status", "says"),
    [
        (500, "Google Gemini: the model list request failed (HTTP 500): Internal error."),
        (403, "Google Gemini: the key may not list the models or the project is restricted (HTTP 403): Internal error."),
        (404, "Google Gemini: the model list request failed (HTTP 404): Internal error."),
    ],
    ids=["500", "403", "404"],
)  # fmt: skip
def test_the_connection_test_names_the_model_list_not_a_transcription(
    recorder, status, says
):
    """The Test sends no audio and names no model (`GET /models`)."""
    recorder.answer = http_error(
        _MODELS_URL, status, '{"error": {"message": "Internal error."}}'
    )
    ok, message = GeminiTranscriber("k").test_connection()
    assert not ok
    assert message == says
    assert "transcription" not in message and "this model" not in message


# --- the wire, against a local server -----------------------------------------


class _Server:
    """A local HTTP server that answers like Google and records what came."""

    def __init__(self, delay_s: float = 0.0):
        self.seen: list[tuple[str, str, dict, bytes]] = []
        self.delay_s = delay_s
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                headers = {name.lower(): value for name, value in self.headers.items()}
                outer.seen.append(("POST", self.path, headers, body))
                time.sleep(outer.delay_s)
                payload = json.dumps(_interaction("Vom Server.")).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    pass

            def log_message(self, *_args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = (
            f"http://127.0.0.1:{self.httpd.server_address[1]}/v1beta/interactions"
        )
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(monkeypatch):
    made: list[_Server] = []

    def start(delay_s: float = 0.0) -> _Server:
        instance = _Server(delay_s)
        made.append(instance)
        monkeypatch.setattr(provider_module, "_INTERACTIONS_URL", instance.url)
        return instance

    yield start
    for instance in made:
        instance.close()


def test_the_request_on_the_wire_carries_the_key_only_in_its_header(server):
    service = server()
    audio = wav_seconds(0.5)

    text = GeminiTranscriber(_KEY, language_mode="en").transcribe_batch(audio)

    assert text == "Vom Server."
    ((method, path, headers, body),) = service.seen
    assert (method, path) == ("POST", "/v1beta/interactions")
    assert headers["x-goog-api-key"] == _KEY
    assert headers["content-type"] == "application/json"
    assert headers["user-agent"].startswith("stt_app")
    assert "authorization" not in headers
    assert _KEY not in path
    sent = json.loads(body)
    assert base64.b64decode(sent["input"][0]["data"]) == audio
    assert sent["generation_config"]["transcription_config"]["language_codes"] == [
        "en-US"
    ]


class _RawServer:
    """A local server whose every answer is `respond(handler)`: for status
    lines and redirects a well-behaved fake would never send."""

    def __init__(self, respond):
        class Handler(BaseHTTPRequestHandler):
            def _any(self):
                length = int(self.headers.get("Content-Length", 0) or 0)
                if length:
                    self.rfile.read(length)
                try:
                    respond(self)
                except OSError:
                    pass

            do_GET = _any
            do_POST = _any

            def log_message(self, *_args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1beta"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def raw_server(monkeypatch):
    made: list[_RawServer] = []

    def start(respond) -> _RawServer:
        instance = _RawServer(respond)
        made.append(instance)
        monkeypatch.setattr(
            provider_module, "_INTERACTIONS_URL", f"{instance.base}/interactions"
        )
        monkeypatch.setattr(provider_module, "_MODELS_URL", f"{instance.base}/models")
        return instance

    yield start
    for instance in made:
        instance.close()


def _send_empty(handler, code: int, reason: str | None = None, headers=()):
    handler.send_response(code, reason)
    for name, value in headers:
        handler.send_header(name, value)
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def test_a_status_line_that_echoes_the_key_does_not_show_it(raw_server):
    """`HTTP/1.1 400 Bad key <key>` with an empty body: `open_request` hands
    out the standard phrase of the status, never the server's, so the key is
    in neither the message, the chained error nor a logged traceback."""
    raw_server(lambda handler: _send_empty(handler, 400, f"Bad key {_KEY}"))

    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber(_KEY).transcribe_batch(wav_seconds(0.2))
    ok, message = GeminiTranscriber(_KEY).test_connection()

    assert _KEY not in str(caught.value)
    assert "Bad Request" in str(caught.value)
    assert "Bad key" not in str(caught.value)
    assert _KEY not in "".join(traceback.format_exception(caught.value))
    assert isinstance(caught.value.__cause__, urllib.error.HTTPError)
    assert not ok
    assert _KEY not in message
    assert "Bad Request" in message


def test_a_malformed_status_line_that_echoes_the_key_shows_neither_it_nor_a_traceback_of_it(
    monkeypatch,
):
    """`BadStatusLine` carries the line the server wrote. The message says what
    happened without it, and the chain printed by `logger.exception` holds no
    server text either."""
    with raw_answer_server(f"HTTP/1.1 Bad key {_KEY}\r\n\r\n".encode()) as base:
        monkeypatch.setattr(
            provider_module, "_INTERACTIONS_URL", f"{base}/interactions"
        )
        with pytest.raises(TranscriptionError) as caught:
            GeminiTranscriber(_KEY).transcribe_batch(wav_seconds(0.2))

    assert str(caught.value) == (
        "Google Gemini transcription failed: the server answered with a malformed "
        "HTTP status line (not valid HTTP; a proxy or an endpoint that is not this "
        "service?)"
    )
    assert _KEY not in "".join(traceback.format_exception(caught.value))


def test_a_redirect_whose_target_holds_the_key_is_refused_without_quoting_it(
    raw_server,
):
    """A 307 on the upload and a 302 on the Test to a path and a query that
    carry the key: refused, the key hidden in the shown target, no query."""
    target = f"http://localhost:9/{_KEY}/models?key={_KEY}"
    code = {"POST": 307, "GET": 302}
    raw_server(
        lambda handler: _send_empty(
            handler, code[handler.command], headers=[("Location", target)]
        )
    )

    with pytest.raises(TranscriptionError) as caught:
        GeminiTranscriber(_KEY).transcribe_batch(wav_seconds(0.2))
    ok, message = GeminiTranscriber(_KEY).test_connection()

    for text in (str(caught.value), message):
        assert "redirected" in text
        assert "http://localhost:9/[hidden]/models" in text
        assert _KEY not in text
        assert "?" not in text.split("localhost:9", 1)[1].split(" ", 1)[0]
    assert not ok


def test_a_service_that_does_not_answer_in_time_fails_within_the_bound(
    server, monkeypatch
):
    server(delay_s=5.0)
    monkeypatch.setattr(provider_module, "_REQUEST_BASE_TIMEOUT_S", 0.5)
    started = time.monotonic()
    with pytest.raises(TranscriptionError, match="Google Gemini transcription failed"):
        # 0.1 s of audio: a bound of 0.6 s.
        GeminiTranscriber("k").transcribe_batch(wav_seconds(0.1))
    assert time.monotonic() - started < 3.0
