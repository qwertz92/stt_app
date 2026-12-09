from __future__ import annotations

import html
import http.client
import io
import json
import traceback
import urllib.error
import urllib.parse
import urllib.request
from functools import partial

import pytest
from _rest_fakes import raw_answer_server

from stt_app.transcriber import _http_utils
from stt_app.transcriber._http_utils import (
    audio_content_type,
    key_redactor,
    multipart_form_data,
)
from stt_app.transcriber.base import TranscriptionError

# The readers require a redactor so that no engine can forget its key; these
# tests are about the shapes they read, so they pass the one that changes nothing.
http_error_suffix = partial(_http_utils.http_error_suffix, redact=str)
read_http_error_detail = partial(_http_utils.read_http_error_detail, redact=str)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("speech.wav", "audio/wav"),
        ("speech.MP3", "audio/mpeg"),
        ("speech.flac", "audio/flac"),
        ("speech.ogg", "audio/ogg"),
        ("speech.opus", "audio/ogg"),
        ("speech.webm", "audio/webm"),
        ("speech.m4a", "audio/mp4"),
        ("speech.aac", "audio/aac"),
        ("speech.unknown", "application/octet-stream"),
    ],
)
def test_audio_content_type_is_suffix_aware(filename, expected):
    assert audio_content_type(filename) == expected


def test_multipart_boundaries_are_random_and_match_the_body():
    first_body, first_header = multipart_form_data(
        fields=[("model", "test")],
        file_field=("file", "audio.wav", b"data", "audio/wav"),
    )
    second_body, second_header = multipart_form_data(
        fields=[("model", "test")],
        file_field=("file", "audio.wav", b"data", "audio/wav"),
    )

    assert first_header != second_header
    first_boundary = first_header.removeprefix("multipart/form-data; boundary=")
    assert f"--{first_boundary}\r\n".encode() in first_body
    assert first_body.endswith(f"--{first_boundary}--\r\n".encode())
    assert second_body != first_body


@pytest.mark.parametrize(
    "file_field",
    [
        ("file\r\nX-Injected: yes", "audio.wav", b"data", "audio/wav"),
        ("file", "audio.wav\r\nX-Injected: yes", b"data", "audio/wav"),
        ("file", "audio.wav", b"data", "audio/wav\r\nX-Injected: yes"),
    ],
)
def test_multipart_rejects_header_injection(file_field):
    with pytest.raises(ValueError, match="must"):
        multipart_form_data(fields=[], file_field=file_field)


def test_multipart_escapes_quoted_header_parameters():
    body, _header = multipart_form_data(
        fields=[('model"variant', "test")],
        file_field=("file", 'my "audio".wav', b"data", "audio/wav"),
    )

    assert b'name="model\\"variant"' in body
    assert b'filename="my \\"audio\\".wav"' in body


def _http_error(body: bytes, code: int = 400, reason: str = "Bad Request"):
    return urllib.error.HTTPError(
        "https://api.example/x", code, reason, {}, io.BytesIO(body)
    )


def test_the_error_detail_is_what_the_provider_said_not_the_status_phrase():
    """`HTTPError.reason` is only "Bad Request".

    A message built from it throws away the one part that tells the user what
    to change -- OpenAI's "Invalid file format", ElevenLabs' quota text,
    Deepgram's rejected parameter -- and four providers built theirs that way
    while Azure alone read the body.
    """
    assert (
        read_http_error_detail(
            _http_error(b'{"error": {"message": "Invalid file format."}}')
        )
        == "Invalid file format."
    )
    assert (
        read_http_error_detail(_http_error(b'{"error": "model not found"}'))
        == "model not found"
    )
    assert read_http_error_detail(_http_error(b'{"message": "Quota exceeded"}')) == (
        "Quota exceeded"
    )
    assert read_http_error_detail(_http_error(b'{"err_msg": "invalid model"}')) == (
        "invalid model"
    )


def test_an_error_object_wrapped_in_a_one_element_list_is_read():
    """Google's Interactions API answered a refused key on 2026-12-08 with
    its error object inside a list; read as raw text, the user would have got
    a JSON fragment instead of "API key not valid"."""
    body = (
        b'[{"error": {"code": 400, "message": "API key not valid. Please pass a '
        b'valid API key.", "status": "INVALID_ARGUMENT"}}]'
    )
    assert read_http_error_detail(_http_error(body)) == (
        "API key not valid. Please pass a valid API key."
    )
    # A longer list is not one error object: it stays raw text.
    assert read_http_error_detail(_http_error(b'[{"error": "a"}, {"error": "b"}]')) == (
        '[{"error": "a"}, {"error": "b"}]'
    )


def test_a_non_json_error_body_is_passed_through_and_capped():
    assert read_http_error_detail(_http_error(b"upstream request timeout")) == (
        "upstream request timeout"
    )
    assert len(read_http_error_detail(_http_error(b'"' + b"x" * 900 + b'"'))) == 300


@pytest.mark.parametrize(
    ("body", "title"),
    [
        pytest.param(
            b"<html><head><title>Zscaler - Access Denied</title></head><body>"
            + b"blocked by policy " * 40
            + b"</body></html>",
            "Zscaler - Access Denied",
            id="proxy-403",
        ),
        pytest.param(
            b"<html>\r\n<head><title>413 Request Entity Too Large</title></head>\r\n"
            b"<body><center><h1>413 Request Entity Too Large</h1></center></body></html>",
            "413 Request Entity Too Large",
            id="nginx-413",
        ),
        pytest.param(
            b"\xef\xbb\xbf<!DOCTYPE html><TITLE>\n  Proxy &amp; Auth\n</TITLE>",
            "Proxy & Auth",
            id="bom-entities-whitespace",
        ),
        pytest.param(
            b"<html><title>" + b"x" * 400 + b"</title></html>",
            "x" * 77 + "...",
            id="long-title",
        ),
    ],
)
def test_a_markup_error_page_is_reported_by_its_title_not_pasted(body, title):
    """A proxy's block page (403 Zscaler, 407, nginx 413) used to be pasted
    into the message as markup (review of 2026-10-03)."""
    detail = read_http_error_detail(_http_error(body))

    assert detail == (
        f'the reply was an HTML page titled "{title}" (a proxy or firewall block page?)'
    )
    assert "<" not in detail
    assert http_error_suffix(_http_error(body)) == f": {detail}"


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body><h1>502 Bad Gateway</h1></body></html>",
        b"<html><title></title></html>",
        b"<html><title>never closed",
        b"\xef\xbb\xbf  <!DOCTYPE html><body>blocked</body>",
        b"<HEAD><meta charset=utf-8></HEAD>",
        b"<body>blocked</body>",
    ],
)
def test_a_markup_error_page_without_a_title_is_named_as_a_page(body):
    assert read_http_error_detail(_http_error(body)) == (
        "the reply was an HTML page (a proxy or firewall block page?)"
    )


@pytest.mark.parametrize(
    "body",
    [
        (
            b'<?xml version="1.0"?><Error><Code>AccessDenied</Code>'
            b"<Message>Denied by bucket policy</Message></Error>"
        ),
        b"<Error><Message>Denied by bucket policy</Message></Error>",
        b"<error>plain text in angle brackets</error>",
    ],
)
def test_an_xml_error_body_is_not_called_an_html_page(body):
    """Only real HTML is a block page; an XML error carries the provider's
    message, which the HTML sentence threw away (review of 2026-10-03)."""
    detail = read_http_error_detail(_http_error(body))
    assert "HTML page" not in detail
    assert detail == body.decode().strip()[:300]


def test_a_page_that_starts_with_an_html_comment_is_still_a_page():
    """`is_markup_page` skips `<!-- ... -->` before the page; so does
    `is_html_page`, or such a block page was quoted as raw markup."""
    page = b"<!-- proxy --><html><head><title>Blocked</title></head></html>"
    assert _http_utils.is_html_page(page)
    assert _http_utils.is_html_page(b"\xef\xbb\xbf <!-- a -->\n<!-- b -->\r\n" + page)
    assert read_http_error_detail(_http_error(page)) == (
        'the reply was an HTML page titled "Blocked" (a proxy or firewall block page?)'
    )
    # What is not HTML stays what it was, a comment before it or not.
    assert not _http_utils.is_html_page(b"<!-- c --><Error><Code>X</Code></Error>")
    assert not _http_utils.is_html_page(b"<!-- never closed <html>")
    assert not _http_utils.is_html_page(b"<!-- only a comment -->")
    assert not _http_utils.is_html_page(b"<!-- c --> plain <html> text")
    assert not _http_utils.is_html_page(b"<!-- " * 5000)


def test_a_title_search_is_bounded_on_a_page_of_unclosed_titles():
    """64 KB of `<title>` without a close was quadratic: 3.95 s."""
    import time

    body = b"<title>" * 9000
    started = time.monotonic()
    detail = read_http_error_detail(_http_error(body))
    assert time.monotonic() - started < 1.0
    assert detail == "the reply was an HTML page (a proxy or firewall block page?)"


def test_an_unreadable_or_empty_body_falls_back_to_the_status_phrase():
    assert read_http_error_detail(_http_error(b"")) == ""
    assert http_error_suffix(_http_error(b"")) == ": Bad Request"
    assert http_error_suffix(_http_error(b'{"error": {"message": "nope"}}')) == ": nope"


def test_a_status_phrase_that_echoes_the_key_is_redacted():
    """A server can put anything into its status line (`HTTP/1.1 400 Bad key
    <key>`); with an empty body that phrase is the whole detail."""
    key = "sk-status-line-secret-123"
    exc = urllib.error.HTTPError(
        "https://api.example/x", 400, f"Bad key {key}", {}, io.BytesIO(b"")
    )
    suffix = _http_utils.http_error_suffix(exc, key_redactor(key))
    assert key not in suffix
    assert suffix == ": Bad key [hidden]"


def _refused_redirect(request, new_url: str, code: int = 307) -> str:
    guard = _http_utils.RedirectGuard("Example")
    with pytest.raises(TranscriptionError) as raised:
        guard.redirect_request(request, io.BytesIO(b""), code, "", {}, new_url)
    return str(raised.value)


def test_a_refused_redirect_never_shows_the_key_in_its_target():
    """A `Location` whose path or query holds the key was quoted whole in the
    refusal (review of 2026-12-08). The path stays (the custom endpoint's
    refusal asks the user to enter that URL) with the key hidden in it; the
    query is never shown."""
    import urllib.request

    key = "AIzaSy-redirect-secret-123"
    upload = urllib.request.Request(
        "http://127.0.0.1:8000/v1/upload", data=b"audio", method="POST"
    )
    upload.add_header("x-goog-api-key", key)
    message = _refused_redirect(
        upload, f"http://127.0.0.1:9000/{key}/x?key={key}&other=1"
    )
    assert key not in message
    assert "http://127.0.0.1:9000/[hidden]/x" in message
    assert "other=1" not in message

    check = urllib.request.Request("https://api.example.com/v1/models")
    check.add_header("Authorization", f"Bearer {key}")
    message = _refused_redirect(check, f"https://other.example.com/{key}/models", 302)
    assert key not in message
    assert "https://other.example.com/[hidden]/models" in message


def test_a_refused_redirect_still_names_the_host_the_request_was_sent_to():
    """`Host` is a header of the request too, but never a credential: hiding
    its value hid the very origin the message must name."""
    import urllib.request

    upload = urllib.request.Request(
        "http://127.0.0.1:50099/v1/upload", data=b"audio", method="POST"
    )
    upload.add_unredirected_header("Host", "127.0.0.1:50099")
    upload.add_header("Authorization", "Bearer sk-host-test-secret-1")
    message = _refused_redirect(upload, "http://127.0.0.1:50099/v1/upload/")
    assert "http://127.0.0.1:50099/v1/upload/" in message


def test_a_refused_redirect_hides_a_key_the_server_put_into_the_host_name():
    """The host is shown, so a key sent in a header is redacted from it,
    whatever case the URL parser gave the host name."""
    import urllib.request

    key = "Lower-and-UPPER-secret-42"
    check = urllib.request.Request("https://api.example.com/v1/models")
    check.add_header("x-api-key", key)
    message = _refused_redirect(check, f"https://{key}.evil.example/", 302)
    assert key.lower() not in message.lower()
    assert "[hidden].evil.example" in message


def test_reading_a_body_that_raises_is_not_an_error_of_its_own():
    class _Unreadable(urllib.error.HTTPError):
        def read(self, *_args, **_kwargs):
            raise OSError("connection reset")

    exc = _Unreadable("https://api.example/x", 500, "Server Error", {}, io.BytesIO(b""))
    assert read_http_error_detail(exc) == ""
    assert http_error_suffix(exc) == ": Server Error"


class _CountingBody(io.BytesIO):
    """Reports how much was actually pulled off the response."""

    def __init__(self, size: int):
        super().__init__(b"x" * size)
        self.read_amounts: list[int | None] = []

    def read(self, amt=None):
        self.read_amounts.append(amt)
        return super().read(amt)


def test_a_huge_error_body_is_not_pulled_into_memory_whole():
    """The 300-char cap is applied to the extracted text, not to the read.

    Measured before this: a 50,000,000-byte error body was read in full to
    produce a 300-character detail. `urlopen(timeout=...)` bounds each socket
    read, not the total, so nothing else stopped it.
    """
    from stt_app.transcriber._http_utils import _MAX_ERROR_BODY_BYTES

    body = _CountingBody(50_000_000)
    exc = urllib.error.HTTPError("https://api.example/x", 400, "Bad Request", {}, body)

    detail = read_http_error_detail(exc)

    assert body.read_amounts == [_MAX_ERROR_BODY_BYTES + 1], body.read_amounts
    assert detail == "the error body exceeded 64 KiB"
    assert body.tell() == _MAX_ERROR_BODY_BYTES + 1, body.tell()


def test_a_normal_json_error_body_is_still_read_and_unwrapped():
    """The bound must not clip a real provider error object."""
    from stt_app.transcriber._http_utils import _MAX_ERROR_BODY_BYTES

    padding = "a" * 4000
    body = (
        '{"padding": "' + padding + '", "error": {"message": "Invalid file format"}}'
    ).encode("utf-8")
    assert len(body) < _MAX_ERROR_BODY_BYTES

    assert read_http_error_detail(_http_error(body)) == "Invalid file format"


def test_a_message_nested_under_detail_is_unwrapped_not_stringified():
    """ElevenLabs' documented shape is `{"detail": {"message": ...}}`.

    The key loop found `detail`, a dict, and `str()`-ed the whole thing: the
    user was shown Python dict syntax with the request id and the parameter
    name, capped mid-dict at 300 characters. Read from the vendor's own error
    page, not assumed.
    """
    body = (
        b'{"detail": {"type": "validation_error", "code": "invalid_parameters", '
        b'"message": "The \'keyterms\' parameter is only supported with the '
        b"'scribe_v2' model. You specified 'scribe_v1'.\", "
        b'"status": "invalid_parameters", "request_id": "3c807fc4c3a1705f9638ecc7", '
        b'"param": "keyterms"}}'
    )

    detail = read_http_error_detail(_http_error(body))

    assert detail == (
        "The 'keyterms' parameter is only supported with the 'scribe_v2' model. "
        "You specified 'scribe_v1'."
    )
    assert "{" not in detail


def test_a_detail_object_without_a_message_still_shows_something_readable():
    body = b'{"detail": {"status": "quota_exceeded", "code": 429}}'

    detail = read_http_error_detail(_http_error(body))

    # The inner `status`, not `str()` of the dict: the parent produced
    # "{'status': 'quota_exceeded', 'code': 429}", which the two assertions
    # this test used to make also accepted.
    assert detail == "quota_exceeded"


def test_an_error_string_under_detail_is_the_message():
    """A LiteLLM/FastAPI gateway answers 403 `{"detail": {"error": "..."}}`;
    the object was shown as JSON text (review of 2026-10-03)."""
    body = b'{"detail": {"error": "Authentication Error, user not allowed"}}'

    assert read_http_error_detail(_http_error(body)) == (
        "Authentication Error, user not allowed"
    )


def test_an_error_object_in_a_successful_reply_is_named():
    from stt_app.transcriber._http_utils import transcript_from_json

    with pytest.raises(TranscriptionError, match="model not found") as raised:
        transcript_from_json(
            b'{"error": {"message": "model not found"}}',
            prefix="Custom endpoint",
            redact=str,
        )
    assert "HTTP 200" in str(raised.value)
    # Without an error member the old message stays.
    with pytest.raises(TranscriptionError, match="has no 'text' field"):
        transcript_from_json(b'{"result": "x"}', prefix="Custom endpoint", redact=str)


def test_an_error_wrapped_in_a_one_element_list_in_a_200_reply_is_named():
    """The list Google's Interactions route wraps its error object in is
    unwrapped for a 200 reply as for an HTTP error, by the same code."""
    wrapped = [{"error": {"message": "quota exceeded for project"}}]
    assert _http_utils.reply_error_text(wrapped, str) == "quota exceeded for project"
    assert _http_utils.reply_error_text([{"error": "a"}, {"error": "b"}], str) == ""


def test_a_detail_that_is_a_plain_string_is_kept_as_before():
    assert (
        read_http_error_detail(_http_error(b'{"detail": "Not Found"}')) == "Not Found"
    )


def test_a_status_phrase_under_error_keeps_the_detail_beside_it():
    """Speechmatics answers `{"code", "error", "detail"}`, where `error` is
    only the status phrase and `detail` is what to change; reading `error`
    alone handed the user "Forbidden" for a missing entitlement."""
    body = b'{"code": 403, "detail": "Entitlement check failed", "error": "Forbidden"}'

    assert read_http_error_detail(_http_error(body)) == (
        "Forbidden: Entitlement check failed"
    )


def test_a_detail_that_already_repeats_the_error_is_not_doubled():
    body = b'{"error": "Job rejected", "detail": "Job rejected: file too long"}'

    assert read_http_error_detail(_http_error(body)) == "Job rejected: file too long"


def test_the_recovered_text_suffix_lives_here_once_for_every_caller():
    """Fun-ASR's recovered-text convention (what a failure leaves behind goes
    into the error, bounded) is shared with the loop over a long recording's
    parts. One definition, imported by both, so the two cannot drift apart:
    Fun-ASR's own tests hold its behaviour, the parts tests the loop's."""
    from stt_app.transcriber import _audio_parts, _http_utils, funasr_provider

    shared = _http_utils.recovered_text_suffix
    assert funasr_provider.recovered_text_suffix is shared
    assert _audio_parts.recovered_text_suffix is shared
    assert not hasattr(funasr_provider.FunAsrTranscriber, "_recovered_suffix")
    assert not hasattr(funasr_provider, "_RECOVERED_TEXT_MAX_CHARS")
    assert _http_utils.RECOVERED_TEXT_MAX_CHARS == 2000


def test_key_redactor_hides_the_key_also_as_json_writes_it_and_ignores_short_values():
    key = 'ab"cd\\ef-0123456789'
    redact = key_redactor(key, "short")
    escaped = json.dumps(key)[1:-1]
    assert escaped != key
    assert redact(f"echo {key} and {escaped}") == "echo [hidden] and [hidden]"
    # A short placeholder would garble ordinary words.
    assert redact("a short word") == "a short word"


def test_key_redactor_also_hides_the_key_without_its_surrounding_blanks():
    """A key stored with a blank is sent with it, but a server or proxy trims
    header values (RFC 9110) and echoes the trimmed key."""
    key = " AIzaSy-0123456789\t"
    redact = key_redactor(key)
    assert redact("bad key AIzaSy-0123456789.") == "bad key [hidden]."
    assert redact(f"bad key{key}.") == "bad key[hidden]."
    # What is left once the blanks are gone is still too short to register.
    assert key_redactor("  short  ")("a short word") == "a short word"


def test_key_redactor_also_hides_the_key_as_html_writes_it():
    """A gateway that answers in an HTML-escaped text echoes `&` as `&amp;`,
    `"` as `&quot;` and `'` as `&#x27;`, `&#39;` or `&apos;`, or leaves the
    apostrophe as it is."""
    key = "ab&cd<ef>\"gh'ij-0123456789"
    redact = key_redactor(key)
    for spelled in (
        html.escape(key),
        html.escape(key, quote=False),
        html.escape(key).replace("&#x27;", "&#39;"),
        html.escape(key).replace("&#x27;", "&apos;"),
        html.escape(key, quote=False).replace('"', "&quot;"),
    ):
        assert spelled != key
        assert redact(f"echo {spelled} again") == "echo [hidden] again", spelled


def test_a_redirect_target_shows_no_percent_encoded_form_of_the_key():
    """`%41` is `A`: a `Location` may write the key with some of its letters
    percent-encoded, which the raw path does not match."""
    key = "AIzaSy-0123456789"
    request = urllib.request.Request(
        "https://api.example.com/v1/models", headers={"x-goog-api-key": key}
    )

    for path in (
        f"/{key}/models",
        "/%41IzaSy-0123456789/models",
        "/AIzaSy%2D0123456789/models",
        "/AIzaSy-0123456789%2Fmodels",
    ):
        shown = _http_utils._display_url(f"https://evil.example{path}", request)
        assert key not in urllib.parse.unquote(shown), path
        assert shown.startswith("https://evil.example/"), path
        assert "[hidden]" in shown, path
    # A path without the key keeps its encoding.
    assert (
        _http_utils._display_url("https://evil.example/my%20models", request)
        == "https://evil.example/my%20models"
    )


def _encoded_again(text: str, times: int) -> str:
    for _ in range(times):
        text = urllib.parse.quote(text, safe="")
    return text


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example/%2541IzaSy-0123456789/models",
        "https://evil.example/%252541IzaSy-0123456789/models",
        f"https://evil.example/{_encoded_again('/AIzaSy-0123456789', 3)}/models",
        "https://%41izasy-0123456789.evil.example/v1",
        "https://%2541izasy-0123456789.evil.example/v1",
        "https://AIZASY-0123456789.evil.example/v1",
        "https://evil.example/aizasy-0123456789/v1",
    ],
    ids=[
        "path-twice",
        "path-three-times",
        "path-slash-and-key-three-times",
        "host-once",
        "host-twice",
        "host-upper-case",
        "path-lower-case",
    ],
)
def test_a_redirect_target_shows_no_key_however_often_it_is_encoded(location):
    """The key written with its letters percent-encoded twice, or in the host
    (which the parser lower-cases and does not decode), was shown whole or
    in 16 of its 17 characters."""
    key = "AIzaSy-0123456789"
    request = urllib.request.Request(
        "https://api.example.com/v1/models", headers={"x-goog-api-key": key}
    )

    shown = _http_utils._display_url(location, request)

    assert "0123456789" not in shown
    assert "[hidden]" in shown
    assert ".evil.example" in shown or shown.startswith("https://evil.example/")


def test_a_redirect_target_encoded_beyond_the_passes_shows_nothing_of_that_part():
    """A text still changing after the bounded decoding may hide a credential."""
    key = "AIzaSy-0123456789"
    request = urllib.request.Request(
        "https://api.example.com/v1/models", headers={"x-goog-api-key": key}
    )
    deep = _encoded_again("%41", 12)

    assert (
        _http_utils._display_url(f"https://evil.example/{deep}", request)
        == "https://evil.example/[hidden]"
    )
    assert (
        _http_utils._display_url(f"https://{deep}.example/v1", request)
        == "https://[hidden]/v1"
    )


def test_a_redirect_target_hides_a_header_value_as_the_server_trims_it():
    """A value stored with blanks is echoed trimmed, and the longest secret is
    hidden first, so no half of a `Bearer <key>` pair stays."""
    request = urllib.request.Request(
        "https://api.example.com/v1/models",
        headers={
            "x-api-key": "  AIzaSy 0123456789  ",
            "Authorization": "Bearer AIzaSy-0123456789",
        },
    )

    assert (
        _http_utils._display_url("https://evil.example/AIzaSy%200123456789/x", request)
        == "https://evil.example/[hidden]/x"
    )
    assert (
        _http_utils._display_url(
            "https://evil.example/Bearer%20AIzaSy-0123456789/x", request
        )
        == "https://evil.example/[hidden]/x"
    )


def test_a_redirect_target_without_a_key_is_shown_as_sent():
    request = urllib.request.Request(
        "https://api.example.com/v1/models",
        headers={"x-goog-api-key": "AIzaSy-0123456789"},
    )

    for url in (
        "https://evil.example/my%20models",
        "https://evil.example/a%2520b/100%25",
        "https://evil.example:8443/v1/%7Euser",
    ):
        assert _http_utils._display_url(url, request) == url


def _user_agent_a_local_server_saw(request_headers: dict[str, str]) -> str:
    """Send one `open_request` GET to a server on 127.0.0.1; its User-Agent."""
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("User-Agent", ""))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/v1/models",
            headers=request_headers,
            method="GET",
        )
        with _http_utils.open_request(request, timeout=10, provider_name="Test"):
            pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
    assert len(seen) == 1
    return seen[0]


@pytest.mark.parametrize(
    ("status", "phrase"),
    [(400, "Bad Request"), (403, "Forbidden"), (599, "HTTP error")],
    ids=["400", "403", "no-standard-phrase"],
)
def test_the_reason_phrase_of_an_http_error_never_comes_from_the_server(status, phrase):
    """A status line may say anything (`HTTP/1.1 400 Bad key <key>`). The
    error `open_request` hands out carries the standard phrase of its status,
    so no traceback or message built from it can print the server's text."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    key = "AIzaSy-0123456789-secret"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status, f"Bad key {key}")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/v1/models", method="GET"
        )
        with pytest.raises(urllib.error.HTTPError) as caught:
            _http_utils.open_request(request, timeout=10, provider_name="Test")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    assert caught.value.code == status
    assert caught.value.reason == phrase
    assert key not in str(caught.value)
    # The fallback of a body-less error shows the standard phrase, and nothing
    # for a status that has none (a placeholder says nothing the status does not).
    assert _http_utils.http_error_suffix(caught.value, key_redactor(key)) == (
        "" if status == 599 else f": {phrase}"
    )


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (b"HTTP/1.1 Bad key {key}\r\n\r\n", http.client.BadStatusLine),
        (b"HTTP/1.1 99 {key}\r\n\r\n", http.client.BadStatusLine),
        (b"{key}\r\n\r\n", http.client.BadStatusLine),
        (b"HTTP/9-{key} 200 OK\r\n\r\n", http.client.UnknownProtocol),
    ],
    ids=["status-not-a-number", "status-out-of-range", "no-http-version", "version"],
)
def test_a_transport_error_holds_no_text_the_server_sent(answer, kind):
    """`BadStatusLine(line)` and `UnknownProtocol(version)` carry the bytes the
    server wrote, so a chained one printed a key the server echoed. The class
    stays (every engine's handling is by class); the text is fixed and the raw
    error is not chained."""
    key = "AIzaSy-0123456789-secret"
    with raw_answer_server(answer.replace(b"{key}", key.encode())) as base:
        request = urllib.request.Request(
            f"{base}/v1/models", headers={"x-goog-api-key": key}
        )
        with pytest.raises(kind) as caught:
            _http_utils.open_request(request, timeout=10, provider_name="Test")

    assert key not in str(caught.value)
    assert key not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.parametrize("malformed", [True, False], ids=["bad-status", "http-error"])
def test_nothing_that_leaves_open_request_has_a_raw_server_error_behind_it(
    monkeypatch, malformed
):
    """The deadline check that follows a malformed answer used to run inside
    the handler: when it raised, the raw `BadStatusLine` was its context and a
    traceback printed the server's line. Here the deadline is over exactly when
    the answer was read, which a race could only hit now and then."""
    key = "AIzaSy-0123456789-secret"
    expired = []

    original_begin = http.client.HTTPResponse.begin

    def begin(self):
        try:
            return original_begin(self)
        finally:
            expired.append(True)

    def remaining(self):
        if expired:
            raise TimeoutError("deadline over")
        return 5.0

    monkeypatch.setattr(http.client.HTTPResponse, "begin", begin)
    monkeypatch.setattr(_http_utils.SocketDeadline, "remaining", remaining)
    answer = (
        f"HTTP/1.1 Bad key {key}\r\n\r\n"
        if malformed
        else f"HTTP/1.1 400 Bad key {key}\r\nContent-Length: 0\r\n\r\n"
    )
    with raw_answer_server(answer.encode()) as base:
        request = urllib.request.Request(
            f"{base}/v1/models", headers={"x-goog-api-key": key}
        )
        with pytest.raises(Exception) as caught:
            _http_utils.open_request(request, timeout=10, provider_name="Test")

    link = caught.value
    while link is not None:
        assert key not in str(link), type(link)
        assert key not in repr(getattr(link, "reason", "")), type(link)
        link = link.__cause__ or link.__context__
    assert key not in "".join(traceback.format_exception(caught.value))


def test_a_remote_disconnect_keeps_its_own_text_and_class():
    with raw_answer_server(b"") as base:
        request = urllib.request.Request(f"{base}/v1/models")
        with pytest.raises(http.client.RemoteDisconnected, match="closed connection"):
            _http_utils.open_request(request, timeout=10, provider_name="Test")


@pytest.mark.parametrize("status", [401, 403, 407, 429])
def test_a_web_page_on_a_4xx_is_a_proxys_or_a_firewalls(status):
    error = _http_utils.web_page_error(
        "Acme model list",
        "Acme",
        status,
        'an HTML page titled "Blocked"',
        "api.acme.test",
    )
    assert str(error) == (
        f"Acme model list: a proxy or firewall answered instead of Acme (HTTP {status}, "
        'an HTML page titled "Blocked"). Ask whoever runs the network to let this app '
        "reach api.acme.test."
    )


@pytest.mark.parametrize("status", [500, 502, 599])
def test_a_web_page_on_a_5xx_is_the_services_or_the_one_in_front_of_it(status):
    error = _http_utils.web_page_error(
        "Acme model list",
        "Acme",
        status,
        'an HTML page titled "Bad Gateway"',
        "api.acme.test",
    )
    assert str(error) == (
        "Acme model list: Acme or something in front of it answered with a web page "
        f'(HTTP {status}, an HTML page titled "Bad Gateway"). The service may be down: '
        "try again later. If it stays, ask whoever runs the network whether this app "
        "may reach api.acme.test."
    )


def test_a_web_page_error_without_a_host_does_not_end_in_reach_dot():
    four = _http_utils.web_page_error("Acme", "Acme", 403, "an HTML page", "")
    five = _http_utils.web_page_error("Acme", "Acme", 502, "an HTML page", "")
    assert str(four) == (
        "Acme: a proxy or firewall answered instead of Acme (HTTP 403, an HTML page). "
        "Ask whoever runs the network to let this app reach it."
    )
    assert str(five) == (
        "Acme: Acme or something in front of it answered with a web page (HTTP 502, "
        "an HTML page). The service may be down: try again later. If it stays, ask "
        "whoever runs the network whether this app may reach it."
    )


def test_a_rest_request_names_the_app_not_python_urllib():
    """Groq's edge (Cloudflare, error 1010) answers HTTP 403 to urllib's own
    `Python-urllib/3.x` and lets a named client through: measured 2026-12-08
    on `GET /openai/v1/models`, where the model list failed with "the API key
    was refused" for a key that transcribed. Every REST request goes through
    `open_request`, so the name is set there once."""
    from stt_app import __version__

    seen = _user_agent_a_local_server_saw({"Accept": "application/json"})
    assert seen == f"stt_app/{__version__}"


def test_a_user_agent_the_caller_set_is_kept():
    assert _user_agent_a_local_server_saw({"User-Agent": "other/1"}) == "other/1"


def test_no_request_of_the_app_calls_itself_a_research_script():
    """`<project> research script` is the name agents give their own one-off
    lookups. Model downloads of the app went out under it on 2026-12-09; the
    app's requests carry `config.APP_USER_AGENT`."""
    from pathlib import Path

    import stt_app

    package = Path(stt_app.__file__).parent
    offenders = [
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "research script" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
