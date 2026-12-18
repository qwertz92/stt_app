"""Tests for the bring-your-own OpenAI-compatible endpoint provider."""

from __future__ import annotations

import html
import io
import json
import logging
import subprocess
import sys
import time
import traceback
import urllib.error

import pytest

from stt_app import process_tree
from stt_app.config import (
    CUSTOM_CHAT_MAX_PART_SECONDS,
    CUSTOM_CHAT_MAX_REQUEST_BYTES,
    CUSTOM_KEY_COMMAND_TTL_S,
    OPENAI_MAX_PART_SECONDS,
    OPENAI_MAX_REQUEST_BYTES,
    remote_batch_part_limit,
)
from stt_app.transcriber import custom_endpoint_provider as provider_module
from stt_app.transcriber._http_utils import redirect_keeps_origin
from stt_app.transcriber.base import (
    TranscriptionCanceled,
    TranscriptionError,
    request_transcription_shutdown,
)
from stt_app.transcriber.custom_endpoint_provider import (
    CustomEndpointModel,
    CustomEndpointTranscriber,
    normalize_custom_endpoint,
)

BASE = "https://llm-gateway.example.com/v1"
SECRET_TOKEN = "eyJ-secret-token-value"
WAV = b"RIFF-not-really-a-wav"


class _Response:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, limit: int = -1) -> bytes:
        return self._payload if limit < 0 else self._payload[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _http_error(code: int, body: str = "") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://x.example", code, "Status", {}, io.BytesIO(body.encode())
    )


class _Server:
    """Stands in for `urlopen`: records requests, answers from a script."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.requests: list[object] = []

    def __call__(self, request, timeout=None, context=None, **_kwargs):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, (dict, list)):
            answer = json.dumps(answer)
        if isinstance(answer, str):
            answer = answer.encode()
        return _Response(answer)


@pytest.fixture
def server(monkeypatch):
    def install(*answers: object) -> _Server:
        fake = _Server(*answers)
        monkeypatch.setattr(provider_module, "open_request", fake)
        return fake

    return install


def _multipart_fields(request) -> dict[str, str]:
    boundary = request.get_header("Content-type").split("boundary=", 1)[1]
    fields: dict[str, str] = {}
    for part in request.data.split(f"--{boundary}".encode())[1:-1]:
        head, _, body = part.partition(b"\r\n\r\n")
        headers = head.decode()
        if "filename=" in headers:
            continue
        name = headers.split('name="', 1)[1].split('"', 1)[0]
        fields[name] = body[: -len(b"\r\n")].decode()
    return fields


def _chat_reply(text: object) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def _transcriber(**kwargs) -> CustomEndpointTranscriber:
    kwargs.setdefault("api_key", "stored-key")
    kwargs.setdefault("endpoint", BASE)
    kwargs.setdefault("model", "whisper-1")
    return CustomEndpointTranscriber(**kwargs)


# -- base URL ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("  https://llm-gateway.example.com/v1/  ", BASE),
        ("http://localhost:8000/v1", "http://localhost:8000/v1"),
        # Nothing is appended: a gateway may serve the routes at its root.
        ("https://llm-gateway.example.com", "https://llm-gateway.example.com"),
        (
            "https://llm-gateway.example.com/openai",
            "https://llm-gateway.example.com/openai",
        ),
    ],
)
def test_the_base_url_is_used_as_given(given, expected):
    assert normalize_custom_endpoint(given) == expected


@pytest.mark.parametrize(
    "bad",
    ["", "llm-gateway.example.com/v1", "ftp://host/v1", "https://host/v1?x=1"],
)
def test_an_unusable_base_url_is_refused_with_an_example(bad):
    with pytest.raises(TranscriptionError, match="https://"):
        normalize_custom_endpoint(bad)


def test_credentials_in_the_url_are_refused():
    with pytest.raises(TranscriptionError, match="user credentials"):
        normalize_custom_endpoint("https://u:p@host/v1")


def test_a_missing_key_and_command_is_refused():
    with pytest.raises(TranscriptionError, match="API key is missing"):
        CustomEndpointTranscriber(api_key="", endpoint=BASE)


# -- transcription API ------------------------------------------------------


def test_the_transcription_request_is_the_openai_shape(server):
    fake = server({"text": "  hallo   welt "})
    transcriber = _transcriber(language_mode="de", custom_vocabulary="Kubernetes, SOAR")

    assert transcriber.transcribe_batch(WAV) == "hallo welt"

    request = fake.requests[0]
    assert request.full_url == f"{BASE}/audio/transcriptions"
    assert request.get_header("Authorization") == "Bearer stored-key"
    assert _multipart_fields(request) == {
        "model": "whisper-1",
        "language": "de",
        "prompt": "Kubernetes, SOAR",
        "response_format": "json",
    }


def test_auto_sends_no_language(server):
    fake = server({"text": "transcript"})
    assert _transcriber().transcribe_batch(WAV) == "transcript"
    assert "language" not in _multipart_fields(fake.requests[0])


# Bodies that are not the JSON the request asked for (`response_format=json`).
# Each was returned as the transcript and pasted (review of 2026-10-01).
_MARKUP_BODIES = [
    pytest.param("\ufeff<!DOCTYPE html><html><body>Sign in</body></html>", id="bom"),
    pytest.param("<!-- proxy --><html><body>Sign in</body></html>", id="comment"),
    pytest.param("<head><title>Sign in</title></head>", id="head"),
    pytest.param('<?xml version="1.0"?><html><body>Sign in</body></html>', id="xml"),
]


@pytest.mark.parametrize("page", _MARKUP_BODIES)
def test_any_markup_page_is_an_error_not_a_transcript(server, page):
    server(page)
    with pytest.raises(TranscriptionError) as raised:
        _transcriber().transcribe_batch(WAV)
    assert "HTML" in str(raised.value)
    assert "Sign in" not in str(raised.value)


def test_a_plain_text_answer_is_an_error_not_a_transcript(server):
    """The request asks for JSON; a text body is the server's error page."""
    server("Internal Server Error")
    with pytest.raises(TranscriptionError, match="not JSON") as raised:
        _transcriber().transcribe_batch(WAV)
    assert "Internal Server Error" in str(raised.value)


def test_no_model_is_refused_before_any_request(server):
    fake = server()
    with pytest.raises(TranscriptionError, match="No model is selected"):
        _transcriber(model="").transcribe_batch(WAV)
    assert fake.requests == []


def test_a_404_points_at_the_base_url_and_the_style(server):
    server(_http_error(404, '{"error": {"message": "no route"}}'))
    with pytest.raises(TranscriptionError) as raised:
        _transcriber().transcribe_batch(WAV)
    assert "no route" in str(raised.value)
    assert "API style" in str(raised.value)


@pytest.mark.parametrize(
    ("mode", "size"), [("transcriptions", "25 MB"), ("chat", "15 MB")]
)
def test_a_413_names_the_fixed_part_size(server, mode, size):
    """A gateway or proxy with a lower body limit answers 413 ("Request Entity
    Too Large"); the part size is fixed, so the message says what is sent and
    what to change instead (review of 2026-10-03)."""
    server(
        _http_error(
            413, "<html><head><title>413 Request Entity Too Large</title></head></html>"
        )
    )
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_mode=mode).transcribe_batch(WAV)
    message = str(raised.value)
    assert "HTTP 413" in message
    assert size in message
    assert "body limit" in message
    if mode == "chat":
        # The chat parts are the smaller ones (15 MB raw, about 20 MB once
        # base64-encoded, against 25 MB): advising the other style here sent
        # the user to larger requests (review of 2026-10-03).
        assert "20 MB base64" in message
        assert "shorter recordings" in message
        assert "will not help" in message
        assert "try the chat style" not in message
    else:
        assert "try the chat style" in message
        assert "15 MB" in message
        assert "shorter recordings" in message


# -- chat completions -------------------------------------------------------


def test_the_chat_request_carries_the_audio_and_the_instruction(server):
    fake = server(_chat_reply('"Hallo Welt."'))
    transcriber = _transcriber(
        api_mode="chat",
        model="gemini-2.5-flash",
        language_mode="de",
        custom_vocabulary="Kubernetes",
    )

    assert transcriber.transcribe_batch(WAV) == "Hallo Welt."

    request = fake.requests[0]
    assert request.full_url == f"{BASE}/chat/completions"
    body = json.loads(request.data)
    assert body["model"] == "gemini-2.5-flash"
    assert body["temperature"] == 0
    assert body["reasoning_effort"] == "low"
    system, user = body["messages"]
    assert system["role"] == "system"
    assert "verbatim" in system["content"]
    assert "German" in system["content"]
    assert "Spell these terms exactly as written: Kubernetes." in system["content"]
    part = user["content"][0]
    assert part["type"] == "input_audio"
    assert part["input_audio"]["format"] == "wav"
    import base64

    assert base64.b64decode(part["input_audio"]["data"]) == WAV


@pytest.mark.parametrize("suffix", [".m4a", ".flac", ".ogg", ".opus", ".webm", ".aac"])
def test_chat_audio_other_than_wav_or_mp3_is_refused_before_sending(
    server, tmp_path, suffix
):
    """`input_audio.format` is `wav` or `mp3` in the OpenAI shape; any other
    suffix was sent as its own name and answered with a 400 that does not
    say why (review of 2026-10-03)."""
    fake = server()
    clip = tmp_path / f"clip{suffix}"
    clip.write_bytes(b"not decoded")
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_mode="chat").transcribe_batch(str(clip))
    message = str(raised.value)
    assert suffix in message
    assert "WAV or MP3" in message
    assert "transcription API" in message
    assert fake.requests == []


def test_chat_audio_as_mp3_is_sent_as_mp3(server, tmp_path):
    fake = server(_chat_reply("ok"))
    clip = tmp_path / "clip.MP3"
    clip.write_bytes(b"ID3 not decoded")
    _transcriber(api_mode="chat").transcribe_batch(str(clip))
    part = json.loads(fake.requests[0].data)["messages"][1]["content"][0]
    assert part["input_audio"]["format"] == "mp3"


def test_transcription_style_sends_any_suffix_unchanged(server, tmp_path):
    fake = server({"text": "ok"})
    clip = tmp_path / "clip.m4a"
    clip.write_bytes(b"not decoded")
    assert _transcriber().transcribe_batch(str(clip)) == "ok"
    assert b'filename="clip.m4a"' in fake.requests[0].data


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("```\nHallo Welt.\n```", "Hallo Welt."),
        ("```text\nHallo Welt.\n```", "Hallo Welt."),
        ("  „Hallo Welt.“ ", "Hallo Welt."),
        (
            [{"type": "text", "text": "Hallo"}, {"type": "text", "text": "Welt."}],
            "Hallo Welt.",
        ),
        ("", ""),
    ],
)
def test_the_chat_reply_is_unwrapped(server, reply, expected):
    server(_chat_reply(reply))
    assert _transcriber(api_mode="chat").transcribe_batch(WAV) == expected


@pytest.mark.parametrize(
    ("message", "finish_reason", "expected"),
    [
        pytest.param(
            {
                "role": "assistant",
                "content": None,
                "refusal": "I can't help with that.",
            },
            "stop",
            "refused: I can't help with that.",
            id="refusal",
        ),
        pytest.param(
            {"role": "assistant", "content": None},
            "length",
            "finish reason 'length'",
            id="length",
        ),
        pytest.param(
            {"role": "assistant"}, "stop", "finish reason 'stop'", id="missing"
        ),
        pytest.param(
            {"role": "assistant", "content": [{"type": "refusal", "refusal": "No."}]},
            "stop",
            "refused: No.",
            id="refusal-part",
        ),
        pytest.param(
            {"role": "assistant", "content": 5},
            "stop",
            "content is not text (int)",
            id="number",
        ),
    ],
)
def test_a_chat_reply_with_null_content_is_an_error_not_silence(
    server, message, finish_reason, expected
):
    """`content: null` is a refusal or a cut-off answer, not "nothing said";
    read as silence, a part of a split recording vanished."""
    server({"choices": [{"message": message, "finish_reason": finish_reason}]})
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_mode="chat").transcribe_batch(WAV)
    assert expected in str(raised.value)


@pytest.mark.parametrize("content", ["The quick brown fox jumps over the", None])
@pytest.mark.parametrize("reason", ["length", "LENGTH", "Length", "max_tokens"])
def test_a_chat_reply_cut_off_at_the_output_limit_is_an_error(server, content, reason):
    """`finish_reason: "length"` (or `max_tokens`, in any case, as some
    gateways spell it) means the model ran out of output tokens: the text it
    carries is the start of the transcript, and pasted as a complete one it
    silently loses the end (review of 2026-10-03)."""
    server(
        {
            "choices": [
                {"message": {"content": content}, "finish_reason": reason},
            ]
        }
    )
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_mode="chat").transcribe_batch(WAV)
    message = str(raised.value)
    assert "output limit" in message
    assert "transcription API" in message
    assert "quick brown fox" not in message


def test_a_chat_reply_with_filtered_transcript_is_an_error(server):
    partial = "The quick brown fox jumps over the"
    server(
        {
            "choices": [
                {"message": {"content": partial}, "finish_reason": "content_filter"},
            ]
        }
    )
    with pytest.raises(TranscriptionError, match="content filter stopped") as raised:
        _transcriber(api_mode="chat").transcribe_batch(WAV)
    assert partial not in str(raised.value)


def test_a_long_refusal_is_shortened_in_the_message(server):
    server({"choices": [{"message": {"content": None, "refusal": "x" * 500}}]})
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_mode="chat").transcribe_batch(WAV)
    assert len(str(raised.value)) < 260


def test_a_chat_reply_without_content_is_an_error(server):
    server({"choices": []})
    with pytest.raises(TranscriptionError, match="no message content"):
        _transcriber(api_mode="chat").transcribe_batch(WAV)


def test_a_refused_reasoning_effort_is_dropped_once_and_remembered(server, caplog):
    fake = server(
        _http_error(
            400, '{"error": {"message": "reasoning_effort minimal is not supported"}}'
        ),
        _chat_reply("eins"),
        _chat_reply("zwei"),
    )
    transcriber = _transcriber(api_mode="chat")

    with caplog.at_level(logging.INFO, logger=provider_module.__name__):
        assert transcriber.transcribe_batch(WAV) == "eins"
        assert transcriber.transcribe_batch(WAV) == "zwei"

    sent = [json.loads(request.data) for request in fake.requests]
    assert "reasoning_effort" in sent[0]
    assert "reasoning_effort" not in sent[1]
    assert "reasoning_effort" not in sent[2]
    assert caplog.text.count("custom_endpoint_reasoning_effort_disabled") == 1
    assert "not supported" not in caplog.text


def test_another_400_is_reported_with_its_detail_and_not_retried(server):
    fake = server(
        _http_error(400, '{"error": {"message": "Content blocks are expected"}}')
    )
    with pytest.raises(TranscriptionError, match="Content blocks are expected"):
        _transcriber(api_mode="chat").transcribe_batch(WAV)
    assert len(fake.requests) == 1


def test_the_part_limits_follow_the_api_style():
    transcriptions = remote_batch_part_limit("custom", "m")
    chat = remote_batch_part_limit("custom", "m", "chat")
    assert (transcriptions.seconds, transcriptions.max_bytes) == (
        OPENAI_MAX_PART_SECONDS,
        OPENAI_MAX_REQUEST_BYTES,
    )
    assert (chat.seconds, chat.max_bytes) == (
        CUSTOM_CHAT_MAX_PART_SECONDS,
        CUSTOM_CHAT_MAX_REQUEST_BYTES,
    )
    # Every other engine ignores the style argument.
    assert remote_batch_part_limit("openai", "gpt-transcribe", "chat") == (
        remote_batch_part_limit("openai", "gpt-transcribe")
    )


def test_the_transcriber_asks_for_the_limit_of_its_own_style(monkeypatch):
    seen: list[object] = []

    def fake_parts(audio, request, *, limit, **_kwargs):
        seen.append(limit)
        return "ok"

    monkeypatch.setattr(provider_module, "transcribe_in_parts", fake_parts)
    _transcriber(api_mode="chat").transcribe_batch(WAV)
    assert seen == [remote_batch_part_limit("custom", "whisper-1", "chat")]


# -- key command ------------------------------------------------------------


class _Runs:
    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def _completed(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def runs(monkeypatch):
    def install(*results: object) -> _Runs:
        fake = _Runs(*results)
        monkeypatch.setattr(provider_module, "run_bounded", fake)
        return fake

    return install


def test_the_command_token_wins_over_the_stored_key_and_is_cached(
    runs, server, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(provider_module.time, "monotonic", lambda: clock[0])
    fake_runs = runs(_completed(f"notice line\n{SECRET_TOKEN}\n"), _completed("t2\n"))
    fake = server({"text": "a"}, {"text": "b"}, {"text": "c"})
    transcriber = _transcriber(key_command="token-helper --print")

    transcriber.transcribe_batch(WAV)
    clock[0] += CUSTOM_KEY_COMMAND_TTL_S - 1
    transcriber.transcribe_batch(WAV)
    clock[0] += 2
    transcriber.transcribe_batch(WAV)

    tokens = [request.get_header("Authorization") for request in fake.requests]
    assert tokens == [f"Bearer {SECRET_TOKEN}", f"Bearer {SECRET_TOKEN}", "Bearer t2"]
    args, kwargs = fake_runs.calls[0]
    assert args == ["token-helper", "--print"]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["timeout"] == 30
    assert "shell" not in kwargs


def test_a_long_token_is_sent_whole(runs, server):
    """A JWT runs to 800+ characters; the error-tail cap must not touch it.

    Measured against a real gateway: a helper printing an 861-character JWT
    was cut to 200 characters and every request answered HTTP 401.
    """
    long_token = "eyJ" + "a" * 900 + ".sig"
    runs(_completed(f"{long_token}\n"))
    fake = server({"text": "ok"})

    assert _transcriber(key_command="helper").transcribe_batch(WAV) == "ok"

    assert fake.requests[0].get_header("Authorization") == f"Bearer {long_token}"


def test_a_401_reruns_the_command_once_and_retries(runs, server):
    fake_runs = runs(_completed("old\n"), _completed("new\n"))
    fake = server(_http_error(401), {"text": "ok"})

    assert _transcriber(key_command="helper").transcribe_batch(WAV) == "ok"

    assert len(fake_runs.calls) == 2
    assert [r.get_header("Authorization") for r in fake.requests] == [
        "Bearer old",
        "Bearer new",
    ]


@pytest.mark.parametrize("api_mode", ["transcriptions", "chat"])
@pytest.mark.parametrize("cancel_during_refresh", [False, True])
@pytest.mark.parametrize("quit_app", [False, True], ids=["cancel-job", "quit-app"])
def test_cancel_during_the_key_command_prevents_the_next_upload(
    monkeypatch, server, api_mode, cancel_during_refresh, quit_app
):
    helper_calls = 0
    canceled = False
    cancel_at = 2 if cancel_during_refresh else 1

    def run_helper(*_args, **_kwargs):
        nonlocal helper_calls, canceled
        helper_calls += 1
        if helper_calls == cancel_at:
            if quit_app:
                request_transcription_shutdown()
            else:
                canceled = True
        return _completed(f"synthetic-token-{helper_calls}\n")

    monkeypatch.setattr(provider_module, "run_bounded", run_helper)
    fake = server(_http_error(401)) if cancel_during_refresh else server()
    transcriber = _transcriber(key_command="helper", api_mode=api_mode)
    transcriber.set_cancel_check(lambda: canceled)

    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(WAV)

    assert helper_calls == cancel_at
    assert len(fake.requests) == (1 if cancel_during_refresh else 0)


def test_a_second_401_fails_without_the_token_in_the_message(runs, server):
    runs(_completed(f"{SECRET_TOKEN}\n"), _completed(f"{SECRET_TOKEN}\n"))
    server(_http_error(401), _http_error(401))
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(key_command="helper").transcribe_batch(WAV)
    assert "HTTP 401" in str(raised.value)
    assert SECRET_TOKEN not in str(raised.value)


@pytest.mark.parametrize("api_mode", ["transcriptions", "chat"])
@pytest.mark.parametrize("reply", ["http-error", "non-json", "json-error"])
def test_transcription_retry_redacts_the_old_and_new_tokens(
    runs, server, api_mode, reply, caplog
):
    old_token, new_token = "synthetic-expired-token", "synthetic-current-token"
    runs(_completed(f"{old_token}\n"), _completed(f"{new_token}\n"))
    detail = f"Denied {old_token} or {new_token}"
    if reply == "http-error":
        answer = _http_error(502, detail)
        answer.msg = f"Denied {old_token}"
    elif reply == "json-error":
        answer = {"error": detail}
    else:
        answer = detail
    fake = server(_http_error(401), answer)

    with caplog.at_level(logging.INFO), pytest.raises(TranscriptionError) as raised:
        try:
            _transcriber(key_command="helper", api_mode=api_mode).transcribe_batch(WAV)
        except TranscriptionError:
            logging.getLogger(__name__).exception("Transcription failed")
            raise

    assert [request.get_header("Authorization") for request in fake.requests] == [
        f"Bearer {old_token}",
        f"Bearer {new_token}",
    ]
    assert old_token not in str(raised.value)
    assert new_token not in str(raised.value)
    assert old_token not in caplog.text
    assert new_token not in caplog.text


def test_a_401_shows_the_reason_the_gateway_gave(server):
    server(_http_error(401, '{"error": {"message": "Key expired on 2026-09-01"}}'))
    with pytest.raises(TranscriptionError) as raised:
        _transcriber().transcribe_batch(WAV)
    message = str(raised.value)
    assert "HTTP 401" in message
    assert "Key expired on 2026-09-01" in message


def test_a_401_that_echoes_the_key_shows_no_reason(server):
    """LiteLLM answers "Invalid proxy server token passed. Received API Key =
    <the key>"; the key must not reach the overlay or the log."""
    key = "sk-secret-TOKEN-123"
    server(
        _http_error(
            401, json.dumps({"error": {"message": f"Invalid token. Received {key}"}})
        )
    )
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_key=key).transcribe_batch(WAV)
    message = str(raised.value)
    assert "HTTP 401" in message
    assert key not in message
    assert "Invalid token" not in message


@pytest.mark.parametrize("use_command", [False, True])
def test_a_secret_is_scrubbed_from_any_other_error_detail(runs, server, use_command):
    secret = "sk-secret-TOKEN-123"
    if use_command:
        runs(_completed(f"{secret}\n"))
        transcriber = _transcriber(api_key="", key_command="helper")
    else:
        transcriber = _transcriber(api_key=secret)
    server(
        _http_error(
            400, f'{{"error": {{"message": "Bad header Bearer {secret} sent"}}}}'
        )
    )
    with pytest.raises(TranscriptionError) as raised:
        transcriber.transcribe_batch(WAV)
    message = str(raised.value)
    assert secret not in message
    assert "Bad header Bearer [hidden] sent" in message


_CUT_KEY = "sk-secret-TOKEN-123abc"


# Visible ASCII a header accepts, but JSON writes escaped.
_ESCAPED_KEY = 'sk"-s\\ecret-123abc'


@pytest.mark.parametrize(
    ("build", "key"),
    [
        pytest.param(
            lambda key: _http_error(
                400, json.dumps({"error": {"message": "x" * 290 + key}})
            ),
            _CUT_KEY,
            id="json-error-capped-at-300",
        ),
        pytest.param(
            lambda key: _http_error(502, "y" * 295 + key + " more"),
            _CUT_KEY,
            id="text-error-capped-at-300",
        ),
        pytest.param(
            lambda key: _http_error(401, json.dumps({"error": "z" * 295 + key})),
            _CUT_KEY,
            id="401-reason-capped-at-300",
        ),
        pytest.param(
            lambda key: "w" * 70 + key,
            _CUT_KEY,
            id="200-not-json-excerpt-capped-at-80",
        ),
        pytest.param(
            lambda key: _http_error(
                400, json.dumps({"error": {"message": "q" * 290 + key}})
            ),
            _ESCAPED_KEY,
            id="key-that-json-escapes",
        ),
    ],
)
def test_a_credential_at_a_truncation_point_leaves_no_fragment(server, build, key):
    """The scrub ran after the 300-character cap in the HTTP reader and the
    80-character cap of an excerpt, so a key echoed near the cut left its
    first characters visible (review of 2026-10-03): redaction now comes
    before any cut."""
    server(build(key))
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_key=key).transcribe_batch(WAV)
    message = str(raised.value)
    assert key[:5] not in message, message
    assert json.dumps(key)[1:7] not in message, message


def test_a_refusal_with_a_credential_at_the_cut_leaves_no_fragment(server):
    server(
        {"choices": [{"message": {"content": None, "refusal": "r" * 70 + _CUT_KEY}}]}
    )
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_key=_CUT_KEY, api_mode="chat").transcribe_batch(WAV)
    assert "sk-" not in str(raised.value), str(raised.value)


def test_a_chat_refusal_part_redacts_a_previously_sent_token_before_capping(
    runs,
    server,
):
    runs(_completed(_CUT_KEY), _completed("synthetic-refreshed-token"))
    refusal = {"refusal": "r" * 70 + _CUT_KEY}
    server(_http_error(401), _chat_reply([refusal]))

    with pytest.raises(TranscriptionError, match=r"model refused: r+\[hidden\]"):
        _transcriber(key_command="helper", api_mode="chat").transcribe_batch(WAV)


@pytest.mark.parametrize("api_mode", ["transcriptions", "chat"])
def test_a_failed_token_refresh_formats_only_redacted_stderr(runs, server, api_mode):
    runs(
        _completed(_CUT_KEY),
        _completed(
            "",
            returncode=3,
            stderr="older diagnostic\n" + "r" * 185 + _CUT_KEY,
        ),
    )
    server(_http_error(401))

    with pytest.raises(TranscriptionError, match=r"exit code 3\): r+\[hidden\]"):
        _transcriber(key_command="helper", api_mode=api_mode).transcribe_batch(WAV)


def test_a_secret_is_scrubbed_from_the_model_list_error_too(server):
    secret = "sk-secret-TOKEN-123"
    server(_http_error(500, f'{{"error": "key {secret} broke"}}'))
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_key=secret).list_models()
    assert secret not in str(raised.value)
    assert "key [hidden] broke" in str(raised.value)


def test_an_html_escaped_static_key_is_hidden_in_a_plain_text_reply(server):
    key = "sk-a&b<c>-0123456789"
    server(_http_error(500, f"quota exceeded for {html.escape(key)}"))
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_key=key).list_models()
    assert "quota exceeded for [hidden]" in str(raised.value)


def test_a_model_list_error_does_not_chain_the_raw_http_error(server):
    secret = "sk-secret-TOKEN-123"
    error = urllib.error.HTTPError(
        "https://x.example", 500, f"key {secret} broke", {}, io.BytesIO(b"")
    )
    server(error)
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_key=secret).list_models()
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    shown = "".join(traceback.format_exception(raised.value))
    assert secret not in shown, shown


@pytest.mark.parametrize(
    "raw",
    [
        "connection to {secret} reset",
        # The message shown for this one is fixed and holds no key, so only
        # the chained raw error could still show it.
        "Invalid header value b'Bearer {secret}'",
    ],
)
def test_a_model_list_transport_error_does_not_chain_the_raw_exception(server, raw):
    secret = "sk-secret-TOKEN-123"
    server(OSError(raw.format(secret=secret)))
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_key=secret).list_models()
    assert raised.value.__cause__ is None
    shown = "".join(traceback.format_exception(raised.value))
    assert secret not in shown, shown


@pytest.mark.parametrize(
    ("old_token", "new_token"),
    [("synthetic-expired-token", "synthetic-current-token"), ("aa5_A", "bb5_B")],
)
def test_a_connection_test_hides_both_tokens_after_a_key_command_retry(
    server, monkeypatch, old_token, new_token
):
    replies = iter((old_token, new_token))
    monkeypatch.setattr(
        CustomEndpointTranscriber,
        "_run_key_command",
        lambda _self, *_tokens: next(replies),
    )
    server(
        _http_error(401, "{}"),
        _http_error(500, json.dumps({"error": f"{old_token} reissued as {new_token}"})),
    )

    ok, message = _transcriber(api_key="", key_command="synthetic").test_connection()

    assert not ok
    assert "[hidden] reissued as [hidden]" in message


@pytest.mark.parametrize(
    ("static_key", "issued_token"),
    [
        ("synthetic-prefix-aa5_A-synthetic-suffix", "aa5_A"),
        ("synthetic-static-key", "prefix-synthetic-static-key-suffix"),
    ],
)
def test_overlapping_credentials_are_hidden_in_full(
    server, monkeypatch, static_key, issued_token
):
    monkeypatch.setattr(
        CustomEndpointTranscriber,
        "_run_key_command",
        lambda _self, *_tokens: issued_token,
    )
    server(_http_error(500, json.dumps({"error": f"{static_key} / {issued_token}"})))

    ok, message = _transcriber(
        api_key=static_key, key_command="synthetic"
    ).test_connection()

    assert not ok
    assert "[hidden] / [hidden]" in message


def test_the_missing_model_message_hides_the_first_token_of_a_successful_retry(
    server, monkeypatch
):
    first_token, replacement = "synthetic-first-token", "synthetic-replacement-token"
    tokens = iter((first_token, replacement))
    monkeypatch.setattr(
        CustomEndpointTranscriber,
        "_run_key_command",
        lambda _self, *_tokens: next(tokens),
    )
    server(
        _http_error(401, "{}"), {"data": [{"id": first_token}, {"id": "safe-model"}]}
    )

    ok, message = _transcriber(
        api_key="", key_command="synthetic", model=first_token
    ).test_connection()

    assert not ok
    assert "model '[hidden]'" in message


def test_a_refused_short_token_is_omitted_from_the_authentication_reason(
    server, monkeypatch
):
    monkeypatch.setattr(
        CustomEndpointTranscriber, "_run_key_command", lambda _self, *_tokens: "id"
    )
    server(_http_error(401, "{}"), _http_error(401, '{"error": "rejected id"}'))

    ok, message = _transcriber(api_key="", key_command="synthetic").test_connection()

    assert not ok
    assert message.endswith("the endpoint refused the token the key command printed.")


@pytest.mark.parametrize("full_echo_offset", [296, 310])
def test_a_refused_token_is_omitted_even_if_its_mask_is_truncated(
    server, monkeypatch, full_echo_offset
):
    first = "synthetic-expired-token-987654321"
    tokens = iter((first, "synthetic-new-token-123456789"))
    monkeypatch.setattr(
        CustomEndpointTranscriber,
        "_run_key_command",
        lambda _self, *_tokens: next(tokens),
    )
    prefix = f"Authorization token {first[:17]}... has expired. "
    detail = prefix.ljust(full_echo_offset, "x") + first
    server(_http_error(401, "{}"), _http_error(401, json.dumps({"error": detail})))

    ok, message = _transcriber(api_key="", key_command="synthetic").test_connection()

    assert not ok
    assert message.endswith("the endpoint refused the token the key command printed.")


def test_a_short_placeholder_key_is_not_scrubbed(server):
    """`none` is a placeholder for a server without authentication, and as a
    word it would be cut out of every message."""
    server(_http_error(500, '{"error": "none of the backends answered"}'))
    with pytest.raises(TranscriptionError, match="none of the backends answered"):
        _transcriber(api_key="none").transcribe_batch(WAV)


def test_a_gateway_error_object_under_detail_is_rendered_as_its_message(server):
    server(
        _http_error(
            403, '{"detail": {"error": "user not allowed to access model whisper-1"}}'
        )
    )
    with pytest.raises(TranscriptionError) as raised:
        _transcriber().transcribe_batch(WAV)
    assert "user not allowed to access model whisper-1" in str(raised.value)
    assert "{" not in str(raised.value)


def test_a_chat_reply_that_is_an_error_object_shows_its_text(server):
    server({"error": {"message": "model gpt-x not found", "type": "invalid"}})
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(api_mode="chat").transcribe_batch(WAV)
    assert "model gpt-x not found" in str(raised.value)
    assert "no message content" not in str(raised.value)


def test_a_transcription_reply_that_is_an_error_object_shows_its_text(server):
    server({"error": {"message": "model whisper-1 not found"}})
    with pytest.raises(TranscriptionError, match="model whisper-1 not found"):
        _transcriber().transcribe_batch(WAV)


def test_a_stored_key_is_not_retried_after_a_401(server):
    fake = server(_http_error(401))
    with pytest.raises(TranscriptionError, match="HTTP 401"):
        _transcriber().transcribe_batch(WAV)
    assert len(fake.requests) == 1


def test_a_failing_command_names_its_exit_code_and_last_stderr_line(runs, server):
    runs(_completed(f"{SECRET_TOKEN}\n", returncode=3, stderr="warn\nlogin expired\n"))
    fake = server()
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(key_command="helper").transcribe_batch(WAV)
    message = str(raised.value)
    assert "exit code 3" in message
    assert "login expired" in message
    assert SECRET_TOKEN not in message
    assert fake.requests == []


def test_a_failing_command_that_printed_a_message_reports_its_exit_code(runs, server):
    """The exit code is judged before the output is: a login helper that
    prints "Please run 'login' first" to stdout and exits 1 used to be
    reported as "printed a token with a space" (review of 2026-10-03)."""
    runs(
        _completed(
            "ERROR: Please run 'login' first\n", returncode=1, stderr="no session\n"
        )
    )
    server()
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(key_command="helper").transcribe_batch(WAV)
    message = str(raised.value)
    assert "exit code 1" in message
    assert "no session" in message
    assert "token with a space" not in message


def test_a_command_that_prints_nothing_is_an_error(runs, server):
    runs(_completed("\n  \n"))
    server()
    with pytest.raises(TranscriptionError, match="printed no token"):
        _transcriber(key_command="helper").transcribe_batch(WAV)


def test_a_command_that_hangs_is_bounded(runs, server):
    runs(subprocess.TimeoutExpired(["helper"], 30))
    server()
    with pytest.raises(TranscriptionError, match="did not finish within 30 s"):
        _transcriber(key_command="helper").transcribe_batch(WAV)


def test_a_missing_command_is_named(runs, server):
    runs(FileNotFoundError())
    server()
    with pytest.raises(TranscriptionError, match="not found: no-such-helper"):
        _transcriber(key_command="no-such-helper --x").transcribe_batch(WAV)


def test_the_program_is_resolved_through_path_and_pathext(runs, server, monkeypatch):
    """`az`, `gcloud` and `npm` are `.cmd` shims on Windows, and CreateProcess
    appends only `.exe`: the command was "not found" although it ran in a
    console (review of 2026-10-03)."""
    monkeypatch.setattr(
        provider_module.shutil,
        "which",
        lambda name, path=None: r"C:\Tools\az.CMD" if name == "az" else None,
    )
    fake_runs = runs(_completed("tok\n"))
    server({"text": "ok"})

    _transcriber(key_command="az account get-access-token").transcribe_batch(WAV)

    assert fake_runs.calls[0][0] == [r"C:\Tools\az.CMD", "account", "get-access-token"]


def test_an_unresolvable_program_is_left_as_typed(runs, server, monkeypatch):
    monkeypatch.setattr(provider_module.shutil, "which", lambda name, path=None: None)
    fake_runs = runs(FileNotFoundError())
    server()
    with pytest.raises(TranscriptionError, match="not found: no-such-helper"):
        _transcriber(key_command="no-such-helper --x").transcribe_batch(WAV)
    assert fake_runs.calls[0][0] == ["no-such-helper", "--x"]


@pytest.mark.skipif(
    provider_module.os.name != "nt", reason="CreateProcess's search order is Windows"
)
def test_the_program_is_searched_like_createprocess_before_path(tmp_path, monkeypatch):
    """CreateProcess looked in the application's directory, then the system
    directories, and only then on PATH; `shutil.which` alone searched PATH, so
    a same-named tool earlier on PATH took the place of the one the key
    command used to start. The three sources, each holding `tool.exe`: the
    application directory wins, then System32, then PATH."""
    app_dir = tmp_path / "app"
    system_root = tmp_path / "windows"
    path_dir = tmp_path / "onpath"
    for folder in (app_dir, system_root / "System32", path_dir):
        folder.mkdir(parents=True)
        (folder / "tool.exe").write_bytes(b"")
    monkeypatch.setattr(provider_module.sys, "executable", str(app_dir / "stt_app.exe"))
    monkeypatch.setenv("SystemRoot", str(system_root))
    monkeypatch.setenv("PATH", str(path_dir))

    def _resolved() -> str:
        # PATHEXT supplies the extension in its own case.
        return provider_module._resolve_program(["tool"])[0].lower()

    assert _resolved() == str(app_dir / "tool.exe").lower()
    (app_dir / "tool.exe").unlink()
    assert _resolved() == str(system_root / "System32" / "tool.exe").lower()
    (system_root / "System32" / "tool.exe").unlink()
    assert _resolved() == str(path_dir / "tool.exe").lower()


@pytest.mark.skipif(
    provider_module.os.name != "nt", reason="PATHEXT resolution is Windows"
)
@pytest.mark.parametrize(
    ("script", "interpreter"),
    [
        ("helper.vbs", "cscript"),
        ("helper.js", "cscript"),
        ("helper.py", "python"),
        ("helper.msc", ""),
    ],
)
def test_a_script_pathext_resolves_to_is_refused_with_its_name(
    tmp_path, monkeypatch, script, interpreter
):
    """`shutil.which` finds `helper.vbs` through PATHEXT, but CreateProcess
    cannot start a script: the user got "not a valid Win32 application" with
    no hint. The message names the file and says what to do."""
    (tmp_path / script).write_text("", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", ".EXE;.VBS;.JS;.PY;.MSC")

    with pytest.raises(TranscriptionError) as raised:
        provider_module._resolve_program(["helper"])

    message = str(raised.value)
    assert script in message.lower()
    if interpreter:
        assert "interpreter" in message
        assert f"{interpreter} " in message
    else:
        # No interpreter to name: generic advice, never another type's.
        assert "cscript" not in message
        assert "python " not in message


@pytest.mark.parametrize("argument", ["a&b", "a|b", "a<b", "a>b", "a^b", "100%"])
def test_a_batch_file_argument_cmd_would_interpret_is_refused(
    runs, server, monkeypatch, argument
):
    """cmd.exe runs a `.cmd`/`.bat` file and reads `&` as a command separator
    (reproduced: `tokcmd.cmd "a&b"` ran `b`) and `%VAR%` as an expansion, so
    such an argument is refused instead of run as something else. The
    argument itself is not echoed: it may be a secret."""
    monkeypatch.setattr(
        provider_module.shutil, "which", lambda name, path=None: r"C:\Tools\az.cmd"
    )
    fake_runs = runs()
    server()
    with pytest.raises(TranscriptionError) as raised:
        _transcriber(key_command=f'az --name "{argument}"').transcribe_batch(WAV)
    message = str(raised.value)
    assert "cmd.exe" in message
    assert argument not in message
    assert fake_runs.calls == []


@pytest.mark.skipif(
    provider_module.os.name != "nt", reason="`.cmd` shims exist only on Windows"
)
def test_a_cmd_shim_on_path_prints_its_token(tmp_path, monkeypatch):
    """The process runner and `PATHEXT` themselves: `shim` resolves to
    `shim.cmd`, which cmd.exe runs."""
    (tmp_path / "token-shim.cmd").write_text(
        "@echo off\r\necho shim-token-%1\r\n", encoding="ascii"
    )
    monkeypatch.setenv("PATH", f"{tmp_path};{provider_module.os.environ['PATH']}")
    transcriber = _transcriber(api_key="", key_command="token-shim A")

    assert transcriber._run_key_command() == "shim-token-A"


def test_the_token_is_never_logged(runs, server, caplog):
    runs(_completed(f"{SECRET_TOKEN}\n"))
    server({"text": "ok"})
    with caplog.at_level(logging.DEBUG):
        _transcriber(key_command="helper").transcribe_batch(WAV)
    assert SECRET_TOKEN not in caplog.text


def test_windows_quoting_keeps_backslashes(monkeypatch):
    monkeypatch.setattr(provider_module.os, "name", "nt")
    assert provider_module._command_arguments(
        r'wsl.exe -e "C:\tools\token helper.exe" --print'
    ) == ["wsl.exe", "-e", r"C:\tools\token helper.exe", "--print"]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param(
            "wsl.exe -e bash -lc 'echo x'",
            ["wsl.exe", "-e", "bash", "-lc", "echo x"],
            id="single-quoted-wsl-script",
        ),
        pytest.param(
            "wsl.exe -e bash -lc 'my-helper --name \"a b\"'",
            ["wsl.exe", "-e", "bash", "-lc", 'my-helper --name "a b"'],
            id="double-quotes-inside-single-quotes-are-literal",
        ),
        pytest.param(
            r"'C:\tools\token helper.exe' --print",
            [r"C:\tools\token helper.exe", "--print"],
            id="single-quoted-path-keeps-backslashes",
        ),
        pytest.param(
            'helper --opt="a b" "C:\\p q\\t.exe"',
            ["helper", "--opt=a b", "C:\\p q\\t.exe"],
            id="a-quote-inside-a-word-groups",
        ),
        pytest.param(
            r"C:\Users\O'Brien\tok.exe --print",
            [r"C:\Users\O'Brien\tok.exe", "--print"],
            id="a-mid-word-apostrophe-is-literal",
        ),
        pytest.param("helper '' \"\"", ["helper", "", ""], id="empty-arguments"),
        # PowerShell's own string syntax: after -Command the quotes are the
        # script's, not the splitter's (regression of ca802d9, reported
        # 2026-10-03).
        pytest.param(
            r"powershell -NoProfile -Command Get-Content 'C:\a b\t.txt'",
            ["powershell", "-NoProfile", "-Command", "Get-Content", r"'C:\a b\t.txt'"],
            id="powershell-command-keeps-single-quotes",
        ),
        pytest.param(
            r"pwsh -c & 'C:\a b\get token.ps1'",
            ["pwsh", "-c", "&", r"'C:\a b\get token.ps1'"],
            id="pwsh-call-operator",
        ),
        pytest.param(
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -Command '$env:USERNAME'",
            [
                r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                "-Command",
                "'$env:USERNAME'",
            ],
            id="powershell-full-path-literal-string",
        ),
        pytest.param(
            "powershell -Command \"Write-Output 'a b'\"",
            ["powershell", "-Command", "Write-Output 'a b'"],
            id="powershell-double-quoted-script-keeps-inner-quotes",
        ),
        pytest.param(
            r"powershell -NoProfile -File 'C:\a b\get token.ps1'",
            ["powershell", "-NoProfile", "-File", r"C:\a b\get token.ps1"],
            id="powershell-file-is-a-path-not-a-script",
        ),
        pytest.param(
            "other.exe -Command 'a b'",
            ["other.exe", "-Command", "a b"],
            id="only-powershell-keeps-quotes",
        ),
    ],
)
def test_windows_quoting_groups_with_single_and_double_quotes(
    monkeypatch, command, expected
):
    """`wsl.exe -e bash -lc 'echo x'` passed `'echo x'` -- quotes included --
    to bash, and `--opt="a b"` was split in two (review of 2026-10-03).
    Backslashes stay literal, which keeps Windows paths intact."""
    monkeypatch.setattr(provider_module.os, "name", "nt")
    assert provider_module._command_arguments(command) == expected


@pytest.mark.parametrize("command", ["helper 'unfinished", 'helper "unfinished'])
def test_an_unclosed_quote_in_the_key_command_is_refused(monkeypatch, command):
    monkeypatch.setattr(provider_module.os, "name", "nt")
    with pytest.raises(TranscriptionError, match="cannot be parsed"):
        provider_module._command_arguments(command)


# -- model list -------------------------------------------------------------


def test_the_model_list_is_filtered_and_sorted(server):
    fake = server(
        {
            "data": [
                {"id": "text-embedding-3", "mode": "embedding"},
                {"id": "gpt-4.1", "mode": "chat"},
                {"id": "dall-e", "mode": "image_generation"},
                {"id": "whisper-1", "mode": "audio_transcription"},
                {"id": "Anything-else"},
                {"id": "gemini-2.5-flash", "mode": "chat"},
                {"id": ""},
                "not-an-object",
                {"id": "whisper-1", "mode": "audio_transcription"},
            ]
        }
    )

    models = _transcriber().list_models()

    assert fake.requests[0].full_url == f"{BASE}/models"
    assert fake.requests[0].get_method() == "GET"
    assert models == [
        CustomEndpointModel("whisper-1", "audio_transcription"),
        CustomEndpointModel("gemini-2.5-flash", "chat"),
        CustomEndpointModel("gpt-4.1", "chat"),
        CustomEndpointModel("Anything-else", ""),
    ]


def test_an_oversized_model_list_is_refused(server, monkeypatch):
    monkeypatch.setattr(provider_module, "_MAX_MODELS_RESPONSE_BYTES", 100)
    server(json.dumps({"data": [{"id": "x" * 200}]}))
    with pytest.raises(TranscriptionError, match="larger than"):
        _transcriber().list_models()


def test_the_model_list_drops_ids_that_echo_the_request_key(server):
    key = 'synthetic-request-"key"'
    server({"data": [{"id": f"speech/{key}"}, {"id": "whisper-1"}]})

    assert _transcriber(api_key=key).list_models() == [
        CustomEndpointModel("whisper-1", "")
    ]


def test_a_model_list_that_is_not_json_points_at_the_url(server):
    # An HTML page has a message of its own (the HTML tests below).
    server("Service Unavailable")
    with pytest.raises(TranscriptionError, match="not JSON"):
        _transcriber().list_models()


def test_the_connection_test_checks_the_chosen_model(server):
    server({"data": [{"id": "whisper-1"}]}, {"data": [{"id": "other"}]})
    ok, message = _transcriber().test_connection()
    assert ok, message
    ok, message = _transcriber().test_connection()
    assert not ok
    assert "does not offer the model 'whisper-1'" in message


@pytest.mark.parametrize(
    "answer",
    [{"data": []}, {"data": ["a", "b"]}, {"data": [{"name": "llama3"}]}, []],
    ids=["empty", "bare-strings", "no-ids", "empty-top-level-list"],
)
def test_the_connection_test_does_not_claim_success_for_a_list_without_ids(
    server, answer
):
    """A reply with nothing parsable was reported as "Connection OK ... 0
    models" (review of 2026-10-03)."""
    server(answer)
    ok, message = _transcriber(model="").test_connection()
    assert not ok
    assert "no usable model ids" in message
    assert "0 models" not in message


def test_streaming_is_not_offered():
    with pytest.raises(NotImplementedError):
        _transcriber().start_stream()


# -- key command: a real process -------------------------------------------

_GRANDCHILD_SCRIPT = r"""
import os, sys, time
heartbeat = sys.argv[1]
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    with open(heartbeat, "a", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()} {time.monotonic()}\n")
    time.sleep(0.1)
"""

_CHILD_SCRIPT = """
import subprocess, sys, time
# Handed the child's own pipes, as `wsl.exe -e ...` or a `.cmd` wrapper hands
# them to the program it starts.
subprocess.Popen(
    [sys.executable, sys.argv[1], sys.argv[2]],
    stdout=sys.stdout,
    stderr=sys.stderr,
)
time.sleep(60)
"""


def _heartbeat(path) -> str:
    try:
        complete_lines, _, _ = path.read_text(encoding="utf-8").rpartition("\n")
    except OSError:
        return ""
    return complete_lines.rpartition("\n")[2]


def _kill_leftover(heartbeat) -> None:
    text = _heartbeat(heartbeat)
    if not text:
        return
    pid = text.split()[0]
    if provider_module.os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", pid],
            timeout=10,
            capture_output=True,
            check=False,
        )
    else:
        import signal

        try:
            provider_module.os.kill(int(pid), signal.SIGKILL)
        except OSError:
            pass


def _assert_windows_grandchild_exited(pid: int) -> None:
    import _winapi

    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
    except OSError as exc:
        # Windows reports ERROR_INVALID_PARAMETER (87) for a PID it no
        # longer has. Permission and other errors must still fail the test.
        if exc.winerror == 87:
            return
        raise
    try:
        assert _winapi.WaitForSingleObject(handle, 5000) == _winapi.WAIT_OBJECT_0, (
            "the grandchild is still running"
        )
    finally:
        _winapi.CloseHandle(handle)


def _assert_key_command_times_out_with_live_grandchild(
    transcriber, heartbeat, monkeypatch
):
    """Establish that a real descendant holds the pipes before timing the wait."""
    communicate = process_tree._communicate_bounded
    measurements: list[tuple[str, float]] = []

    def communicate_after_startup(*args, **kwargs):
        # The runner has already started the command and, on Windows, placed
        # it in the job. Let the interpreter and shim start under a separate
        # deadline, then exercise the real pipe wait, timeout, and tree kill.
        startup_deadline = time.monotonic() + 15.0
        while (
            not (ready := _heartbeat(heartbeat)) and time.monotonic() < startup_deadline
        ):
            time.sleep(0.02)
        started = time.monotonic()
        try:
            return communicate(*args, **kwargs)
        finally:
            measurements.append((ready, time.monotonic() - started))

    monkeypatch.setattr(process_tree, "_communicate_bounded", communicate_after_startup)
    monkeypatch.setattr(provider_module, "CUSTOM_KEY_COMMAND_TIMEOUT_S", 2.0)
    try:
        with pytest.raises(TranscriptionError, match="did not finish within 2 s"):
            transcriber._run_key_command()
        [(ready, elapsed)] = measurements
        assert ready, "the grandchild never published its heartbeat before the timeout"
        # Both child and grandchild keep the pipes open for 60 s. Allow for
        # Windows tree termination and pipe draining after the 2 s budget.
        assert elapsed < 12.0, f"the timeout of 2 s took {elapsed:.1f} s"
        if provider_module.os.name == "nt":
            _assert_windows_grandchild_exited(int(ready.split()[0]))
        else:
            before = _heartbeat(heartbeat)
            time.sleep(0.6)
            assert _heartbeat(heartbeat) == before, "the grandchild is still running"
    except BaseException:
        _kill_leftover(heartbeat)
        raise


def test_a_key_command_whose_grandchild_holds_the_pipe_is_still_bounded(
    tmp_path, monkeypatch
):
    """The timeout bounds the whole call and takes the process tree with it.

    `subprocess.run(timeout=...)` kills the direct child only and then reads
    its pipes to the end, which a grandchild holding them keeps open:
    reproduced at 15.1 s on a 2 s timeout before this was fixed.
    """
    grandchild = tmp_path / "grandchild.py"
    grandchild.write_text(_GRANDCHILD_SCRIPT, encoding="utf-8")
    child = tmp_path / "child.py"
    child.write_text(_CHILD_SCRIPT, encoding="utf-8")
    heartbeat = tmp_path / "heartbeat.txt"
    command = (
        subprocess.list2cmdline(
            [sys.executable, str(child), str(grandchild), str(heartbeat)]
        )
        if provider_module.os.name == "nt"
        else " ".join([sys.executable, str(child), str(grandchild), str(heartbeat)])
    )
    transcriber = _transcriber(api_key="", key_command=command)

    _assert_key_command_times_out_with_live_grandchild(
        transcriber, heartbeat, monkeypatch
    )


@pytest.mark.skipif(
    provider_module.os.name != "nt", reason="`.cmd` shims exist only on Windows"
)
def test_a_cmd_shim_whose_grandchild_holds_the_pipe_is_bounded_and_ended(
    tmp_path, monkeypatch
):
    """cmd.exe sits between the key command and what it starts, so the job
    object must still reach the grandchild through it."""
    grandchild = tmp_path / "grandchild.py"
    grandchild.write_text(_GRANDCHILD_SCRIPT, encoding="utf-8")
    child = tmp_path / "child.py"
    child.write_text(_CHILD_SCRIPT, encoding="utf-8")
    heartbeat = tmp_path / "heartbeat.txt"
    (tmp_path / "hang-shim.cmd").write_text(
        f'@"{sys.executable}" "{child}" "{grandchild}" "{heartbeat}"\r\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", f"{tmp_path};{provider_module.os.environ['PATH']}")
    transcriber = _transcriber(api_key="", key_command="hang-shim")

    _assert_key_command_times_out_with_live_grandchild(
        transcriber, heartbeat, monkeypatch
    )


_EXITING_CHILD_SCRIPT = """
import subprocess, sys
# Starts a program that inherits the pipes, prints the token and exits 0: the
# token has arrived, but the pipes stay open as long as the grandchild runs.
subprocess.Popen(
    [sys.executable, sys.argv[1], sys.argv[2]],
    stdout=sys.stdout,
    stderr=sys.stderr,
)
print("child-token", flush=True)
"""


def test_a_key_command_that_exits_while_its_grandchild_holds_the_pipe(
    tmp_path, monkeypatch
):
    """The token arrived with exit code 0; the call must not wait for EOF.

    Before: `communicate` waited for the grandchild to close the inherited
    pipes, the call failed with the timeout although the token had arrived,
    and the grandchild -- an orphan once its parent had exited, which
    `taskkill /T` cannot reach -- kept running (review of 2026-10-01).
    """
    grandchild = tmp_path / "grandchild.py"
    grandchild.write_text(_GRANDCHILD_SCRIPT, encoding="utf-8")
    child = tmp_path / "child.py"
    child.write_text(_EXITING_CHILD_SCRIPT, encoding="utf-8")
    heartbeat = tmp_path / "heartbeat.txt"
    monkeypatch.setattr(provider_module, "CUSTOM_KEY_COMMAND_TIMEOUT_S", 8.0)
    parts = [sys.executable, str(child), str(grandchild), str(heartbeat)]
    command = (
        subprocess.list2cmdline(parts)
        if provider_module.os.name == "nt"
        else " ".join(parts)
    )
    transcriber = _transcriber(api_key="", key_command=command)

    started = time.monotonic()
    try:
        assert transcriber._run_key_command() == "child-token"
        elapsed = time.monotonic() - started
        assert elapsed < 5.0, f"the call waited {elapsed:.1f} s for the pipes"
        time.sleep(0.5)
        before = _heartbeat(heartbeat)
        time.sleep(0.6)
        assert _heartbeat(heartbeat) == before, "the grandchild is still running"
    finally:
        _kill_leftover(heartbeat)


def test_a_silent_helper_with_a_lingering_descendant_reports_no_token(
    tmp_path, monkeypatch
):
    """Exit 0, nothing on stdout, a tool still holding the pipes: the helper
    did finish, so the error is "printed no token" with its stderr tail, not
    "did not finish within 30 s" after the whole timeout (and not holding the
    token lock that long)."""
    child = tmp_path / "silent_child.py"
    child.write_text(
        "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],\n"
        "                 stdout=sys.stdout, stderr=sys.stderr)\n"
        "sys.stderr.write('run login first\\n')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(provider_module, "CUSTOM_KEY_COMMAND_TIMEOUT_S", 20.0)
    monkeypatch.setattr(provider_module, "CUSTOM_KEY_COMMAND_LATE_TOKEN_GRACE_S", 1.0)
    parts = [sys.executable, str(child)]
    command = (
        subprocess.list2cmdline(parts)
        if provider_module.os.name == "nt"
        else " ".join(parts)
    )
    transcriber = _transcriber(api_key="", key_command=command)

    started = time.monotonic()
    with pytest.raises(TranscriptionError) as raised:
        transcriber._run_key_command()

    assert "printed no token (exit code 0)" in str(raised.value)
    assert "run login first" in str(raised.value)
    assert time.monotonic() - started < 10


def test_a_real_key_command_prints_its_token(monkeypatch):
    """The process runner itself, not a stand-in for it."""
    script = "print('notice'); print('real-token')"
    if provider_module.os.name == "nt":
        command = subprocess.list2cmdline([sys.executable, "-c", script])
    else:
        import shlex

        command = shlex.join([sys.executable, "-c", script])
    transcriber = _transcriber(api_key="", key_command=command)

    assert transcriber._run_key_command() == "real-token"


# -- redirects (real HTTP servers on the loopback interface) ----------------


class _RecordingHandler:
    """Builds `BaseHTTPRequestHandler` classes for the two loopback servers."""

    @staticmethod
    def target(seen: list):
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                seen.append(
                    (self.command, self.path, self.headers.get("Authorization"))
                )
                if self.path.endswith("/models") or self.path.endswith("/models/"):
                    body = json.dumps({"data": [{"id": "whisper-1"}]}).encode()
                else:
                    body = json.dumps({"text": "leaked"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _answer
            do_POST = _answer

            def log_message(self, *_args):
                pass

        return Handler

    @staticmethod
    def redirector(location_for):
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                location = location_for(self.path)
                if location is None:
                    body = json.dumps({"data": [{"id": "whisper-1"}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = _answer
            do_POST = _answer

            def log_message(self, *_args):
                pass

        return Handler


@pytest.fixture
def loopback(monkeypatch):
    """Start loopback HTTP servers; no proxy may stand in between."""
    import http.server
    import threading

    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    started: list = []

    def start(handler) -> int:
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        started.append(httpd)
        return httpd.server_address[1]

    yield start
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()


def test_a_redirect_to_another_origin_never_carries_the_key(loopback):
    """127.0.0.1:A -> localhost:B is another origin; the Bearer key stays home.

    urllib's default redirect handler copies every header, Authorization
    included, to whatever host the Location names -- and from https to http
    it sends the key in clear.
    """
    seen: list = []
    target_port = loopback(_RecordingHandler.target(seen))
    redirect_port = loopback(
        _RecordingHandler.redirector(
            lambda path: f"http://localhost:{target_port}{path}"
        )
    )
    transcriber = _transcriber(
        api_key=SECRET_TOKEN, endpoint=f"http://127.0.0.1:{redirect_port}/v1"
    )

    with pytest.raises(TranscriptionError) as raised:
        transcriber.list_models()
    with pytest.raises(TranscriptionError) as raised_upload:
        transcriber.transcribe_batch(WAV)

    assert seen == [], f"the other origin was contacted: {seen}"
    for message in (str(raised.value), str(raised_upload.value)):
        assert "redirect" in message.lower()
        assert f"localhost:{target_port}" in message
        assert SECRET_TOKEN not in message


def test_a_same_origin_redirect_of_the_model_list_is_followed(loopback):
    """A gateway that adds a trailing slash keeps working, key and all."""
    seen: list = []

    def location(path):
        return None if path.endswith("/") else f"{path}/"

    class Recording(_RecordingHandler.redirector(location)):
        def _answer(self):
            seen.append((self.command, self.path, self.headers.get("Authorization")))
            super()._answer()

        do_GET = _answer

    port = loopback(Recording)
    transcriber = _transcriber(api_key="k", endpoint=f"http://127.0.0.1:{port}/v1")

    assert transcriber.list_models() == [CustomEndpointModel("whisper-1", "")]
    assert seen == [
        ("GET", "/v1/models", "Bearer k"),
        ("GET", "/v1/models/", "Bearer k"),
    ]


def test_oversized_http_error_does_not_quote_a_truncated_credential(
    loopback, monkeypatch
):
    from stt_app.transcriber._http_utils import _MAX_ERROR_BODY_BYTES

    key = "prefix-SYNTH-key-with-x"
    body = (("x" * (_MAX_ERROR_BODY_BYTES - 12)) + key).encode()

    class OversizedError(_RecordingHandler.target([])):
        def do_GET(self):
            self.send_response(500)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    monkeypatch.setattr(
        CustomEndpointTranscriber, "_run_key_command", lambda _self, *_tokens: "x"
    )
    port = loopback(OversizedError)
    transcriber = _transcriber(
        api_key=key, key_command="synthetic", endpoint=f"http://127.0.0.1:{port}/v1"
    )

    ok, message = transcriber.test_connection()

    assert not ok
    assert "HTTP 500" in message
    assert "body exceeded 64 KiB" in message
    assert "SYNTH" not in message


def test_a_redirected_upload_is_refused_rather_than_resent_as_a_get(loopback):
    """urllib turns a redirected POST into a GET without its body.

    The endpoint then answered a request that carried no audio -- typically
    HTTP 405, which names nothing the user can act on.
    """
    seen: list = []

    def location(path):
        return None if path.endswith("/") else f"{path}/"

    class Recording(_RecordingHandler.redirector(location)):
        def _answer(self):
            seen.append((self.command, self.path))
            super()._answer()

        do_GET = _answer
        do_POST = _answer

    port = loopback(Recording)
    transcriber = _transcriber(api_key="k", endpoint=f"http://127.0.0.1:{port}/v1")

    with pytest.raises(TranscriptionError, match="redirected") as raised:
        transcriber.transcribe_batch(WAV)

    assert seen == [("POST", "/v1/audio/transcriptions")]
    assert f"127.0.0.1:{port}/v1/audio/transcriptions/" in str(raised.value)


@pytest.mark.parametrize(
    ("old", "new", "allowed"),
    [
        ("https://gw.example/v1/models", "https://gw.example/v1/models/", True),
        ("https://gw.example/v1/models", "https://GW.example:443/v1/x", True),
        ("http://gw.example/v1/models", "https://gw.example/v1/models", True),
        ("https://gw.example/v1/models", "http://gw.example/v1/models", False),
        ("https://gw.example/v1/models", "https://other.example/v1/models", False),
        ("https://gw.example/v1/models", "https://gw.example:8443/v1/models", False),
        ("http://127.0.0.1:8000/v1", "http://localhost:8000/v1", False),
        ("http://gw.example:8080/v1", "https://gw.example/v1", False),
    ],
)
def test_which_redirects_may_carry_the_key(old, new, allowed):
    assert redirect_keeps_origin(old, new) is allowed


# -- a key a header cannot carry --------------------------------------------


def test_a_stored_key_with_a_line_break_is_refused_without_echoing_it(loopback, caplog):
    """`http.client` refuses the header with the whole value in its message.

    That message reached the overlay and the log: "Invalid header value
    b'Bearer <key>...'". The key is refused before any request instead, and
    nothing that names it is shown or logged.
    """
    seen: list = []
    port = loopback(_RecordingHandler.target(seen))
    key = "sk-first-half\nsecond-half-SECRET"

    with caplog.at_level(logging.DEBUG), pytest.raises(TranscriptionError) as raised:
        _transcriber(
            api_key=key, endpoint=f"http://127.0.0.1:{port}/v1"
        ).transcribe_batch(WAV)

    message = str(raised.value)
    assert "line break" in message
    for fragment in ("sk-first-half", "second-half-SECRET"):
        assert fragment not in message
        assert fragment not in caplog.text
    assert seen == []


def test_a_command_token_with_a_control_character_is_refused(runs, server):
    runs(_completed("tok\x00en-SECRET\n"))
    fake = server({"text": "ok"})

    with pytest.raises(TranscriptionError) as raised:
        _transcriber(key_command="helper").transcribe_batch(WAV)

    assert "en-SECRET" not in str(raised.value)
    assert fake.requests == []


def test_an_invalid_header_value_never_reaches_the_message(server):
    """Defence in depth: whatever builds the header, its value stays out."""
    server(ValueError("Invalid header value b'Bearer leaked-SECRET'"))

    with pytest.raises(TranscriptionError) as raised:
        _transcriber().transcribe_batch(WAV)

    assert "leaked-SECRET" not in str(raised.value)


# -- answers that are not a transcript --------------------------------------


_LOGIN_PAGE = (
    "<!DOCTYPE html>\n<html><head><title>Sign in</title></head>"
    "<body>Your session expired. Please sign in.</body></html>"
)


@pytest.mark.parametrize("page", [_LOGIN_PAGE, "  <html><body>Blocked</body></html>"])
def test_an_html_page_is_never_returned_as_the_transcript(server, page):
    """A proxy's login or block page answers 200 with HTML.

    Read as a plain-text transcript, the page was pasted into the user's
    document.
    """
    server(page)
    with pytest.raises(TranscriptionError) as raised:
        _transcriber().transcribe_batch(WAV)
    message = str(raised.value)
    assert "HTML" in message
    assert "Sign in" not in message and "Blocked" not in message


def test_an_html_model_list_names_the_page_rather_than_json(server):
    server(_LOGIN_PAGE)
    with pytest.raises(TranscriptionError, match="HTML"):
        _transcriber().list_models()


def test_a_json_answer_without_text_is_an_error_naming_its_keys(server):
    """A JSON shape without `text` is not "no speech". (An `error` member is
    shown by its own text instead: see the 200-with-error test.)"""
    server({"result": "x", "id": "x"})
    with pytest.raises(TranscriptionError) as raised:
        _transcriber().transcribe_batch(WAV)
    message = str(raised.value)
    assert "'text'" in message
    assert "result" in message and "id" in message


def test_an_empty_text_field_is_still_an_empty_transcript(server):
    """Silence is answered with `"text": ""`, which must stay a valid answer."""
    server({"text": ""})
    assert _transcriber().transcribe_batch(WAV) == ""


# -- a base URL pasted with its route ---------------------------------------


@pytest.mark.parametrize(
    "pasted",
    [
        f"{BASE}/audio/transcriptions",
        f"{BASE}/chat/completions/",
        f"{BASE}/models",
        f"{BASE}/Audio/Transcriptions",
    ],
)
def test_a_pasted_route_is_taken_off_the_base_url(pasted):
    """Users paste the request URL their gateway documents; the app then
    posted to `.../audio/transcriptions/audio/transcriptions` and got a 404."""
    assert normalize_custom_endpoint(pasted) == BASE


def test_a_prefix_that_only_resembles_a_route_is_kept():
    assert (
        normalize_custom_endpoint("https://gw.example/my-models")
        == "https://gw.example/my-models"
    )


# -- model list ordering ----------------------------------------------------


def test_speech_models_without_a_mode_are_listed_first(server):
    """OpenAI's own list carries no `mode`; whisper-1 sat behind dozens of
    chat and image models in alphabetical order."""
    server(
        {
            "data": [
                {"id": "babbage-002"},
                {"id": "dall-e-3"},
                {"id": "gpt-4o"},
                {"id": "gpt-4o-mini-tts"},
                {"id": "gpt-4o-transcribe"},
                {"id": "tts-1"},
                {"id": "whisper-1"},
                {"id": "Systran/faster-whisper-small"},
            ]
        }
    )
    ids = [model.id for model in _transcriber().list_models()]
    assert ids[:3] == ["gpt-4o-transcribe", "Systran/faster-whisper-small", "whisper-1"]
    assert set(ids) == {
        "babbage-002",
        "dall-e-3",
        "gpt-4o",
        "gpt-4o-mini-tts",
        "gpt-4o-transcribe",
        "tts-1",
        "whisper-1",
        "Systran/faster-whisper-small",
    }
