"""Shared HTTP helpers for REST-based remote transcription providers.

These helpers exist so the OpenAI and ElevenLabs providers (and any future
HTTP-only provider) do not duplicate identical multipart encoding and SSL
error formatting.
"""

from __future__ import annotations

import contextlib
import copy
import html
import http.client
import io
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from collections.abc import Callable, Sequence
from heapq import merge
from pathlib import Path

from ..config import APP_USER_AGENT, DOC_SSL_PROXY_PATH
from ..ssl_utils import create_ssl_context
from ._socket_deadline import SocketDeadline
from .base import (
    RECEIVED_BEFORE_FAILURE,
    TranscriptionError,
    keep_model_refusal_mark,
)

_AUDIO_CONTENT_TYPE_BY_SUFFIX = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".webm": "audio/webm",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
}


def audio_content_type(filename: str) -> str:
    """Return a deterministic audio MIME type for supported import suffixes."""
    return _AUDIO_CONTENT_TYPE_BY_SUFFIX.get(
        Path(str(filename or "")).suffix.lower(),
        "application/octet-stream",
    )


def _quoted_header_parameter(value: str, *, label: str) -> str:
    normalized = str(value)
    if "\r" in normalized or "\n" in normalized:
        raise ValueError(f"Multipart {label} must not contain CR or LF characters.")
    return normalized.replace("\\", "\\\\").replace('"', '\\"')


def multipart_form_data(
    *,
    fields: Sequence[tuple[str, str] | tuple[str, str, str]],
    file_field: tuple[str, str, bytes, str],
) -> tuple[bytes, str]:
    """Encode a multipart/form-data request body.

    A field is ``(name, value)`` or, for a part that carries its own
    ``Content-Type`` (a JSON settings part), ``(name, value, content_type)``.
    ``file_field`` is ``(form_field_name, filename, file_bytes, content_type)``.
    Returns ``(body_bytes, content_type_header_value)``.
    """
    boundary = f"stt-app-{secrets.token_hex(24)}"
    lines: list[bytes] = []

    for name, value, *part_type in fields:
        quoted_name = _quoted_header_parameter(name, label="field name")
        type_line = ""
        if part_type:
            field_type = str(part_type[0]).strip()
            if not field_type or "\r" in field_type or "\n" in field_type:
                raise ValueError("Multipart content type must be a single line.")
            type_line = f"Content-Type: {field_type}\r\n"
        lines.extend(
            [
                f"--{boundary}\r\n".encode(),
                (
                    f'Content-Disposition: form-data; name="{quoted_name}"\r\n'
                    f"{type_line}\r\n"
                ).encode(),
                f"{value}\r\n".encode(),
            ]
        )

    field_name, filename, data, content_type = file_field
    quoted_field_name = _quoted_header_parameter(field_name, label="file field name")
    quoted_filename = _quoted_header_parameter(filename, label="filename")
    safe_content_type = str(content_type).strip()
    if not safe_content_type or "\r" in safe_content_type or "\n" in safe_content_type:
        raise ValueError("Multipart content type must be a non-empty single line.")
    lines.extend(
        [
            f"--{boundary}\r\n".encode(),
            (
                f'Content-Disposition: form-data; name="{quoted_field_name}"; '
                f'filename="{quoted_filename}"\r\n'
            ).encode(),
            f"Content-Type: {safe_content_type}\r\n\r\n".encode(),
            data,
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )

    body = b"".join(lines)
    return body, f"multipart/form-data; boundary={boundary}"


def normalize_transcript_text(value: object) -> str:
    """Collapse whitespace runs and trim, defensively handling ``None``."""
    return " ".join(str(value or "").strip().split()).strip()


_BYTE_ORDER_MARK = b"\xef\xbb\xbf"
_BODY_EXCERPT_MAX_CHARS = 80

# Takes text the server sent and returns it with credentials removed. Applied
# before any cut to a maximum length: scrubbed afterwards, a key that straddles
# the cut leaves its first characters in the message (review of 2026-10-03).
Redactor = Callable[[str], str]


def _unredacted(text: str) -> str:
    return text


KEY_SCRUBBED = "[hidden]"
KEY_SCRUBBED_BLOCK = "█"
# A shorter "secret" is a test value or a placeholder, and replacing it would
# garble ordinary words in the message.
_MIN_SECRET_CHARS = 8


def _spellings(value: str) -> set[str]:
    """`value` as a reply may write it: plain, as a JSON string body writes it
    (`"` and a backslash escaped) and as an HTML-escaped text writes it
    (`&amp;`, `&lt;`, `&gt;`; the quotes left alone, both as entities with the
    apostrophe as `&#x27;`, `&#39;` or `&apos;`, or only `"` as `&quot;`)."""
    escaped = html.escape(value)
    marks_only = html.escape(value, quote=False)
    return {
        value,
        json.dumps(value)[1:-1],
        escaped,
        marks_only,
        escaped.replace("&#x27;", "&#39;"),
        escaped.replace("&#x27;", "&apos;"),
        marks_only.replace('"', "&quot;"),
    }


def key_redactor(
    *secrets: str,
    min_secret_chars: int = _MIN_SECRET_CHARS,
    replacement: str = KEY_SCRUBBED,
    short_secrets: Sequence[str] = (),
) -> Redactor:
    """A redactor that replaces each secret, also as a body writes it.

    A gateway may echo the credential it refused ("quota exceeded for <key>")
    in a 200 reply's `error` object or in a 4xx body; the text reaches the
    overlay and the log. A key holding `"`, a backslash, `&`, `<` or `>`
    appears escaped in a JSON or an HTML-escaped body, so each spelling goes.
    A key stored with a leading or trailing blank is sent with it, but a
    server or proxy trims header values (RFC 9110) and echoes the trimmed
    key, so that form goes too. Every function below that quotes server-supplied
    text requires one (`redact`), so an engine cannot forget its key.
    """
    credentials = [(secret, min_secret_chars) for secret in secrets]
    credentials.extend((secret, 1) for secret in short_secrets)
    forms = {
        form
        for secret, minimum in credentials
        for variant in (secret, secret.strip())
        if variant and len(variant) >= minimum
        for form in _spellings(variant)
    }
    if not forms:
        return _unredacted
    marker = (
        KEY_SCRUBBED_BLOCK
        if any(form in replacement for form in forms)
        else replacement
    )

    def occurrences(text: str, form: str):
        start = text.find(form)
        while start >= 0:
            yield start, start + len(form)
            start = text.find(form, start + 1)

    def redact(text: str) -> str:
        # Match the original text so one replacement cannot hide part of
        # another credential or cause a second replacement of the marker.
        parts: list[str] = []
        end = 0
        for start, stop in merge(*(occurrences(text, form) for form in forms)):
            if not parts or start > end:
                parts.extend((text[end:start], marker))
            end = max(end, stop)
        if not parts:
            return text
        parts.append(text[end:])
        return "".join(parts)

    return redact


@contextlib.contextmanager
def errors_scrubbed(redact: Redactor):
    """Lets no `TranscriptionError` raised inside show what `redact` hides.

    For the engines whose messages are built from an SDK exception or a
    WebSocket message (Groq, AssemblyAI, Fun-ASR, the custom endpoint): a
    server that echoes the credential it refused must not get it into the
    overlay or the log. The original is not chained (`from None`).
    """
    try:
        yield
    except TranscriptionError as exc:
        message = str(exc)
        scrubbed = redact(message)
        if scrubbed == message:
            raise
        replacement = TranscriptionError(scrubbed)
        keep_model_refusal_mark(exc, replacement)
        raise replacement from None


def is_markup_page(payload: bytes) -> bool:
    """Whether a response body is an HTML or XML page rather than JSON.

    JSON never starts with ``<``, and a proxy's sign-in or block page does,
    whatever comes first: a byte-order mark, ``<!-- ... -->``, ``<?xml ...?>``
    or a bare ``<head>``. Matching ``<!doctype html``/``<html`` only let each
    of those through as a transcript (review of 2026-10-01).
    """
    return payload.lstrip().removeprefix(_BYTE_ORDER_MARK).lstrip().startswith(b"<")


def body_excerpt(payload: bytes | str, redact: Redactor = _unredacted) -> str:
    """The start of a body on one line, short enough for an error message."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8-sig", errors="replace")
    text = " ".join(redact(payload).split())
    if len(text) > _BODY_EXCERPT_MAX_CHARS:
        text = text[: _BODY_EXCERPT_MAX_CHARS - 3] + "..."
    return text


# What follows a page's first characters is never looked at beyond this: a
# `<title>` is in the head, and an unbounded lazy search was quadratic on a
# body of unclosed `<title>` tags (3.95 s for 64 KB, review of 2026-10-03).
_PAGE_HEAD_BYTES = 4096
_HTML_START = re.compile(rb"<(?:!doctype\s+html|html|head|body|title)\b", re.IGNORECASE)
_PAGE_TITLE = re.compile(rb"<title[^>]*>(.*?)</title\s*>", re.IGNORECASE | re.DOTALL)
_PAGE_TAG = re.compile(r"<[^>]*>")
_MARKUP_ERROR_HINT = "(a proxy or firewall block page?)"


def is_html_page(payload: bytes) -> bool:
    """Whether a body starts like an HTML page, as opposed to any markup.

    Narrower than `is_markup_page`: an XML error body
    (`<Error><Code>AccessDenied</Code><Message>...`) is markup but carries
    the provider's message, which calling it an HTML page threw away. The
    start is `<!doctype html`, `<html`, `<head`, `<body` or `<title`, after
    whitespace and a byte-order mark; leading ``<!-- ... -->`` comments are
    skipped as `is_markup_page` skips them (a proxy's page may open with one).
    """
    head = payload[:_PAGE_HEAD_BYTES].lstrip().removeprefix(_BYTE_ORDER_MARK).lstrip()
    while head.startswith(b"<!--"):
        end = head.find(b"-->")
        if end < 0:
            return False
        head = head[end + 3 :].lstrip()
    return _HTML_START.match(head) is not None


def is_page_instead_of_text(payload: bytes) -> bool:
    """Whether a body that should be plain text is a proxy's HTML page.

    For the engines whose transcript is plain text (Speechmatics' `format=txt`,
    Groq's `response_format="text"`), where a dictation may itself start with a
    tag name ("<html> is the root element."): a page starts like HTML
    (`is_html_page`) and also holds a closing tag.
    """
    return is_html_page(payload) and b"</" in payload


def markup_page_description(
    payload: bytes, redact: Redactor = _unredacted, *, hint: bool = True
) -> str:
    """What to say about an HTML page that came where JSON was expected.

    The page's own `<title>` ("Zscaler - Access Denied", "413 Request Entity
    Too Large") as text only -- tags dropped, entities decoded, one line, 80
    characters -- or a fixed sentence when there is none. The page itself is
    never shown: it is a proxy's, not the provider's, and as markup it
    filled the message (review of 2026-10-03). Without `hint` the guess at
    whose page it is stays off, for a caller whose sentence already says so.
    """
    suffix = f" {_MARKUP_ERROR_HINT}" if hint else ""
    match = _PAGE_TITLE.search(payload[:_PAGE_HEAD_BYTES])
    if match:
        title = _PAGE_TAG.sub(
            " ", html.unescape(match.group(1).decode("utf-8", errors="replace"))
        )
        title = body_excerpt(title, redact)
        if title:
            return f'an HTML page titled "{title}"{suffix}'
    return f"an HTML page{suffix}"


def json_from_reply(payload: bytes, *, prefix: str, redact: Redactor) -> object:
    """The parsed JSON of an answer that must be JSON, or an error naming what came.

    An HTML page (a proxy's sign-in or block page, status 200) and a body that
    is not JSON (a plain "Internal Server Error") each get a sentence that
    starts with ``prefix``, never the parser's "Expecting value: line 1".
    """
    if is_markup_page(payload):
        raise TranscriptionError(
            f"{prefix}: the answer is an HTML page instead of JSON -- "
            "typically a proxy's sign-in or block page."
        )
    try:
        return json.loads(payload.decode("utf-8-sig", errors="replace"))
    except ValueError as exc:
        excerpt = body_excerpt(payload, redact)
        raise TranscriptionError(
            f"{prefix}: the answer is not JSON"
            + (f" (it begins: {excerpt})." if excerpt else " (it is empty).")
        ) from exc


def missing_field_error(
    parsed: object, *, prefix: str, field: str, redact: Redactor
) -> TranscriptionError:
    """The error for a JSON answer that holds no transcript.

    An ``error`` member the gateway put into its 200 answer is quoted (it is
    what the user can act on); otherwise the answer's own keys are named.
    """
    error_text = reply_error_text(parsed, redact)
    if error_text:
        return TranscriptionError(
            f"{prefix}: the server answered HTTP 200 with an error: {error_text}"
        )
    # Member names are the server's text like any other: a reply that echoes
    # the key as a member name must not put it into the message.
    keys = redact(
        ", ".join(sorted(str(key) for key in parsed)[:8])
        if isinstance(parsed, dict)
        else type(parsed).__name__
    )
    return TranscriptionError(
        f"{prefix}: the answer has no '{field}' field (it holds: {keys or 'nothing'})."
    )


def transcript_from_json(
    payload: bytes,
    *,
    prefix: str,
    accept_bare_string: bool = False,
    redact: Redactor,
    field: str = "text",
) -> str:
    """The ``text`` of a transcription answer, or an error naming what came.

    ``field`` names the member that holds the transcript (``transcript`` for
    Meta; every other provider's is ``text``).

    For providers asked for JSON. ``"text": ""`` is a valid answer (nothing
    said). An HTML page, a body that is not JSON (a plain "Internal Server
    Error"), or JSON without a string ``text`` is not: read as silence or
    as a transcript, it was pasted, or a part of a split recording dropped.
    ``prefix`` starts every message ("Custom endpoint", "Mistral
    transcription failed"); ``accept_bare_string`` takes a top-level JSON
    string as the transcript.
    """
    parsed = json_from_reply(payload, prefix=prefix, redact=redact)
    if accept_bare_string and isinstance(parsed, str):
        return normalize_transcript_text(parsed)
    value = parsed.get(field) if isinstance(parsed, dict) else None
    if not isinstance(value, str):
        raise missing_field_error(parsed, prefix=prefix, field=field, redact=redact)
    return normalize_transcript_text(value)


# The recovered text goes into a user-facing error, and the overlay's error
# detail is selectable, so it can be copied out of the failure. Bounded so a
# very long dictation cannot fill the overlay end to end; the audio is kept
# for Retry either way.
RECOVERED_TEXT_MAX_CHARS = 2000


def recovered_text_suffix(finalized: list[str], current: str) -> str:
    """Name what the service had already delivered, if anything.

    Every exit of a Fun-ASR request other than `task-finished` used to discard
    the sentences already received -- measured: two finished sentences lost to
    a server close, to a read timeout, and to a `task-failed`. The WAV is kept
    for Retry, so nothing is unrecoverable, but a re-run costs the whole
    upload and transcription again and this text is often the entire
    dictation minus its last words. It is reported rather than returned:
    returning it would hand back a silently truncated transcript that reads
    exactly like a complete one. The loop over a long recording's parts
    (`_audio_parts.transcribe_in_parts`) reports the parts before a failed one
    the same way.
    """
    parts = [part for part in [*finalized, current] if part]
    # One guard, not two: an empty `parts` joins to "" and so does a list
    # of nothing but whitespace, and both reach the same answer here.
    text = normalize_transcript_text(" ".join(parts))
    if not text:
        return ""
    if len(text) > RECOVERED_TEXT_MAX_CHARS:
        text = text[:RECOVERED_TEXT_MAX_CHARS].rstrip() + "..."
    return f'{RECEIVED_BEFORE_FAILURE}"{text}"'


# What is read off the socket, as opposed to what survives into the message.
# The 300-character cap below is applied to the extracted text and says
# nothing about how much reached memory first: `exc.read()` without a cap
# reads the whole body. A 50,000,000-byte error body was pulled off in full
# to produce a 300-character
# detail (measured with a counting body behind a real HTTPError). 64 KiB is
# far more than any provider's JSON error object and small enough to be
# uninteresting; a body that overruns it stops parsing as JSON and falls
# through to the truncated-text arm, which is the right answer for a response
# that large.
_MAX_ERROR_BODY_BYTES = 64 * 1024


def nested_error_text(value: object) -> str:
    """The human-readable text inside a provider's nested error object, or "".

    `str()` of such an object hands the user Python dict syntax with the
    request id in it, capped mid-dict, so every provider that can receive one
    unwraps it instead -- the HTTP readers below through
    `read_http_error_detail`, Fun-ASR through its own `task-failed` header,
    which is a parsed WebSocket frame and never passes through an
    `HTTPError`. The order is the one the HTTP shapes need (a gateway's
    `{"detail": {"error": "..."}}` included) and is shared rather than
    copied so the two cannot drift.

    Uncapped on purpose: each caller applies its own cap (300 characters for
    the HTTP providers, `_FAILURE_DETAIL_MAX_CHARS` for Fun-ASR), and a
    helper that capped as well would silently apply the tighter of the two.
    """
    if not isinstance(value, dict):
        return ""
    for key in ("message", "detail", "error", "status", "code"):
        inner = value.get(key)
        if isinstance(inner, str) and inner.strip():
            return inner.strip()
    return ""


def _single_error_object(parsed: object) -> object:
    """The object inside a one-element list, else `parsed` unchanged.

    Google's Interactions API wraps its error object in a one-element list
    (`[{"error": {"code": 400, "message": "API key not valid. ..."}}]`,
    answered live on 2026-12-08); its other routes send the object bare. A
    longer list is not one error object and stays as it is.
    """
    if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
        return parsed[0]
    return parsed


def reply_error_text(parsed: object, redact: Redactor) -> str:
    """The text of an `error` member of a reply that answered HTTP 200, or "".

    Some gateways report a failed backend call inside a 200 reply
    (`{"error": {"message": ...}}`); read as a transcript or a chat reply it
    showed only "no 'text' field" or "no message content", which hid the one
    thing the user could act on (review of 2026-10-03). Capped like an HTTP
    error detail.
    """
    parsed = _single_error_object(parsed)
    if not isinstance(parsed, dict):
        return ""
    error = parsed.get("error")
    text = error.strip() if isinstance(error, str) else nested_error_text(error)
    return redact(text)[:300]


def read_http_error_detail(exc: urllib.error.HTTPError, redact: Redactor) -> str:
    """What the provider said (`_read_http_error_detail`), also kept on the
    exception as `stt_vendor_detail`: the body can be read once, and
    `base.model_refusal_marked` decides from it whether the refusal was
    about the model."""
    cached = getattr(exc, "stt_vendor_detail", None)
    if isinstance(cached, str):
        return cached
    detail_redacted = False

    def remember_redaction(text: str) -> str:
        nonlocal detail_redacted
        scrubbed = redact(text)
        detail_redacted = detail_redacted or scrubbed != text
        return scrubbed

    detail = _read_http_error_detail(exc, remember_redaction)
    try:
        exc.stt_vendor_detail = detail  # type: ignore[attr-defined]
        exc.stt_vendor_detail_redacted = detail_redacted  # type: ignore[attr-defined]
    except AttributeError:
        pass
    return detail


def html_error_page(exc: urllib.error.HTTPError, redact: Redactor) -> str:
    """`an HTML page titled "..."` when the error's body was a web page, else "".

    For an engine whose own sentence for a status would blame the key or the
    model: a page instead of the vendor's JSON is a proxy's or a firewall's
    answer, and the sentence should say that (review of 2026-12-08).
    """
    read_http_error_detail(exc, redact)
    page = getattr(exc, "stt_html_page", "")
    return page if isinstance(page, str) else ""


def web_page_error(
    prefix: str, vendor: str, status: int, page: str, host: str
) -> TranscriptionError:
    """The error for a web page that answered where the vendor's JSON belongs.

    `page` is `html_error_page`'s description. On a 4xx (401, 403, 407...) the
    page is a proxy's or a firewall's, and the network is what to ask about. On
    a 5xx it is the vendor's own edge (an nginx or Cloudflare outage page) or
    whatever sits in front of it: the service may simply be down, so the wait
    comes first and the network only if it stays.
    """
    target = host or "it"
    if 500 <= status <= 599:
        return TranscriptionError(
            f"{prefix}: {vendor} or something in front of it answered with a web "
            f"page (HTTP {status}, {page}). The service may be down: try again "
            "later. If it stays, ask whoever runs the network whether this app "
            f"may reach {target}."
        )
    return TranscriptionError(
        f"{prefix}: a proxy or firewall answered instead of {vendor} (HTTP "
        f"{status}, {page}). Ask whoever runs the network to let this app reach "
        f"{target}."
    )


def _read_http_error_detail(exc: urllib.error.HTTPError, redact: Redactor) -> str:
    """Return what the provider actually said, or "" when it said nothing.

    `HTTPError.reason` is only the status phrase -- "Bad Request" -- so a
    message built from it throws away the one part that tells the user what to
    change: OpenAI's "Invalid file format", ElevenLabs' quota text, Deepgram's
    rejected parameter. The body is read once (an HTTPError is a response
    object), JSON is unwrapped where the common shapes allow, and the result is
    capped so a provider cannot push an HTML error page into a dialog. The
    read itself is capped too -- see `_MAX_ERROR_BODY_BYTES`.
    """
    try:
        payload = exc.read(_MAX_ERROR_BODY_BYTES + 1)
    except Exception:
        return ""
    if len(payload) > _MAX_ERROR_BODY_BYTES:
        # A clipped body can end inside a credential that is then
        # impossible to redact by matching its complete value.
        return f"the error body exceeded {_MAX_ERROR_BODY_BYTES // 1024} KiB"
    if is_html_page(payload):
        # A proxy's block page (403 Zscaler, 407, nginx 413), not the
        # provider's answer: reported by its title instead of pasted.
        try:
            exc.stt_html_page = markup_page_description(  # type: ignore[attr-defined]
                payload, redact, hint=False
            )
        except AttributeError:
            pass
        return f"the reply was {markup_page_description(payload, redact)}"
    # Credentials come out of the body before it is parsed and out of every
    # extracted text before it is cut to 300 characters (a JSON-escaped form of
    # a credential survives the first and is caught by the second).
    raw = redact(payload.decode("utf-8", errors="replace"))
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
    except Exception:
        return raw.strip()[:300]
    parsed = _single_error_object(parsed)
    if isinstance(parsed, dict):
        # Two nesting levels cover every documented shape: OpenAI's
        # `{"error": {"message"}}`, ElevenLabs' `{"detail": {"message"}}`,
        # Deepgram's flat `message` / `err_msg`, Azure's wrapped `error`. A
        # nested object without a `message` used to be `str()`-ed whole, so
        # the user read Python dict syntax with the request id in it, capped
        # mid-dict; the nested object's own text fields are tried first and
        # the JSON text is the last resort.
        error = parsed.get("error")
        detail = parsed.get("detail")
        if (
            isinstance(error, str)
            and error.strip()
            and isinstance(detail, str)
            and detail.strip()
        ):
            # Speechmatics' shape, `{"code": 403, "error": "Forbidden",
            # "detail": "Entitlement check failed"}`: `error` is only the
            # status phrase and `detail` is the part that says what to change,
            # so the two are kept together (unless the detail already starts
            # with the phrase).
            error, detail = error.strip(), detail.strip()
            if detail.lower().startswith(error.lower()):
                return redact(detail)[:300]
            return redact(f"{error}: {detail}")[:300]
        for key in ("error", "message", "detail", "err_msg"):
            value = parsed.get(key)
            if isinstance(value, dict):
                unwrapped = nested_error_text(value)
                if unwrapped:
                    return redact(unwrapped)[:300]
                continue
            if isinstance(value, str) and value.strip():
                return redact(value.strip())[:300]
        # Anything else -- a number, a list, an empty object -- reads better as
        # the JSON text itself than as `str()` of one field.
    return raw.strip()[:300]


def http_error_suffix(exc: urllib.error.HTTPError, redact: Redactor) -> str:
    """`": <what the provider said>"`, falling back to the status phrase.

    The phrase is the server's text like the body: a status line such as
    `HTTP/1.1 400 Bad key <key>` with an empty body put the key into the
    message (review of 2026-12-08), so it is redacted and capped the same way.
    """
    detail = read_http_error_detail(exc, redact)
    if detail:
        return f": {detail}"
    phrase = redact(str(exc.reason))[:300]
    # `open_request`'s placeholder for a status without a standard phrase adds
    # nothing to "(HTTP 522)".
    return "" if phrase == _UNKNOWN_STATUS_PHRASE else f": {phrase}"


def format_ssl_error_message(provider_name: str) -> str:
    """Return the standard SSL/proxy error message for a remote provider."""
    return (
        f"{provider_name}: SSL certificate verification failed "
        "(likely a corporate proxy such as Zscaler). "
        "Set SSL_CERT_FILE or REQUESTS_CA_BUNDLE to your corporate CA .pem. "
        f"See {DOC_SSL_PROXY_PATH} for details."
    )


# -- opening a request that carries a key -----------------------------------

_DEFAULT_PORTS = {"http": 80, "https": 443}
# The phrase of a status `http.client.responses` has none for.
_UNKNOWN_STATUS_PHRASE = "HTTP error"
# What replaces the server's own bytes in a malformed answer's exception.
_MALFORMED_STATUS_LINE = (
    "the server answered with a malformed HTTP status line (not valid HTTP; a proxy "
    "or an endpoint that is not this service?)"
)
_UNKNOWN_HTTP_VERSION = "the server answered with an unsupported HTTP version"
_DISPLAY_URL_MAX_CHARS = 200
DEFAULT_REDIRECT_HINT = (
    "A network proxy or a changed service address can cause this; check the "
    "proxy settings or try again later."
)


def header_value_unsafe(value: str) -> bool:
    """Whether a header value holds a character an HTTP header cannot carry.

    Printable ASCII only: `http.client` refuses a line break with the whole
    header value in its message (the key included), and encodes the rest as
    Latin-1, so a pasted key with a stray newline, a non-breaking space or a
    typographic quote fails in a way that would print the key.
    """
    return any(not ("\x20" <= character <= "\x7e") for character in value)


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    return (
        scheme,
        (parts.hostname or "").lower(),
        parts.port or _DEFAULT_PORTS.get(scheme),
    )


def redirect_keeps_origin(old_url: str, new_url: str) -> bool:
    """Whether a redirect stays where the key may go.

    The same scheme, host and port, or the upgrade from http to https on the
    default ports of one host. Anything else -- another host, another port, or
    https to http, which would send the key in clear -- is another origin.
    """
    try:
        old_scheme, old_host, old_port = _origin(old_url)
        new_scheme, new_host, new_port = _origin(new_url)
    except ValueError:
        return False
    if not old_host or old_host != new_host:
        return False
    if (old_scheme, old_port) == (new_scheme, new_port):
        return True
    return (old_scheme, old_port, new_scheme, new_port) == ("http", 80, "https", 443)


# Headers whose values are never credentials; `Host` above all, whose value is
# the origin the message must still name.
_PLAIN_HEADERS = frozenset(
    {"host", "content-type", "content-length", "accept", "user-agent", "connection"}
)


def _display_url(url: str, request: urllib.request.Request) -> str:
    """Scheme, host, port and path of a URL the server named, without its
    query and without the request's credentials.

    The path stays: the custom endpoint's refusal asks the user to enter the
    URL the server redirects to, and a trailing slash or a `/v1` is often the
    whole difference. But a `Location` can carry the key in its path or its
    host (review of 2026-12-08: it was quoted whole), so every credential
    header value of the request, its trimmed form and each word of one
    (`Bearer <key>`), is hidden from the shown URL in any case (the parser
    lower-cases a host and decodes neither part), before it is cut to length.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "an invalid URL"
    # Longest first, so that `Bearer <key>` goes whole and not as its two words;
    # the trimmed form too, as `key_redactor` does.
    secrets = sorted(
        {
            secret
            for name, value in request.header_items()
            if name.lower() not in _PLAIN_HEADERS
            for secret in {str(value), str(value).strip(), *str(value).split()}
            if len(secret) >= _MIN_SECRET_CHARS
        },
        key=len,
        reverse=True,
    )
    shown = (
        f"{parts.scheme}://{_shown_part(host, secrets)}{port}"
        f"{_shown_part(parts.path, secrets, f'/{KEY_SCRUBBED}')}"
    )
    for secret in secrets:
        shown = re.sub(re.escape(secret), KEY_SCRUBBED, shown, flags=re.IGNORECASE)
    return shown[:_DISPLAY_URL_MAX_CHARS]


# How often a shown URL part is percent-decoded to look for a credential in it:
# a `Location` may encode the key twice (`%2541` is `%41` is `A`).
_URL_DECODE_PASSES = 5


def _shown_part(part: str, secrets: list[str], unreadable: str = KEY_SCRUBBED) -> str:
    """The host or path of a URL as it is shown: as sent, unless it holds a
    credential once decoded, then decoded (the caller hides the credential).
    A part still changing after `_URL_DECODE_PASSES` decodings is shown as
    `unreadable`."""
    decoded = part
    for _ in range(_URL_DECODE_PASSES + 1):
        again = urllib.parse.unquote(decoded)
        if again == decoded:
            break
        decoded = again
    else:
        return unreadable
    lowered = decoded.lower()
    return decoded if any(secret.lower() in lowered for secret in secrets) else part


class RedirectGuard(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only where it cannot leak the key or drop the audio.

    urllib's own handler copies every header, `Authorization` included, to
    whatever host `Location` names (reproduced: 127.0.0.1:A -> localhost:B
    received the Bearer key), and turns a redirected POST into a GET without
    its body, which the server answers with an HTTP 405 that names nothing
    the user can act on. An upload is therefore never redirected, and a GET
    only within its origin (a redirect inside one origin sends the key to the
    host the user already trusts with it).
    """

    def __init__(self, provider_name: str, hint: str = DEFAULT_REDIRECT_HINT) -> None:
        super().__init__()
        self._provider_name = provider_name
        self._hint = hint

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = _display_url(newurl, req)
        if req.data is not None:
            refusal = (
                f"{self._provider_name}: the server redirected the upload (HTTP "
                f"{code}) to {target}. It was not followed, so the API key and "
                f"the audio stay where they were. {self._hint}"
            )
        elif not redirect_keeps_origin(req.full_url, newurl):
            refusal = (
                f"{self._provider_name}: the server redirected (HTTP {code}) to "
                f"another origin, {target}; the API key is not sent there. "
                f"{self._hint}"
            )
        else:
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        try:
            fp.close()
        except Exception:
            pass
        raise TranscriptionError(refusal)


def _deadline_connection(connection_type, deadline, host, **kwargs):
    kwargs["timeout"] = deadline.remaining()
    connection = connection_type(host, **kwargs)

    def connect_tcp(address, _timeout, source_address):
        sock = deadline.connect_tcp(address, source_address)
        try:
            deadline.track(sock)
            sock.settimeout(deadline.remaining())
        except BaseException:
            sock.close()
            raise
        return sock

    # http.client uses this per-connection hook before proxy CONNECT and TLS.
    # urllib drops its reference to the socket before handing back a response.
    connection._create_connection = connect_tcp
    return connection


class _DeadlineHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline):
        super().__init__()
        self._deadline = deadline

    def http_open(self, request):
        return self.do_open(self._connection, request)

    def _connection(self, host, **kwargs):
        return _deadline_connection(
            http.client.HTTPConnection, self._deadline, host, **kwargs
        )


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, deadline, *, context):
        super().__init__(context=context)
        self._deadline = deadline

    def https_open(self, request):
        return self.do_open(self._connection, request, context=self._context)

    def _connection(self, host, **kwargs):
        return _deadline_connection(
            http.client.HTTPSConnection, self._deadline, host, **kwargs
        )


def _checked_upload(request: urllib.request.Request, check: Callable[[], None]):
    """Defer the last cancellation poll until http.client needs the audio.

    The connection, TLS handshake and request headers may all take time.
    Yield the original bytes in one block with the same Content-Length.
    Leave the caller's request reusable and keep polling, cleanup and
    response handling independent of a later cancellation.
    """
    data = request.data

    def body():
        check()
        yield data

    checked = copy.copy(request)
    checked.headers = request.headers.copy()
    checked.unredirected_hdrs = request.unredirected_hdrs.copy()
    checked.data = body()
    checked.add_unredirected_header("Content-Length", str(len(data)))
    return checked


def open_request(
    request: urllib.request.Request,
    *,
    timeout: float,
    provider_name: str,
    redirect_hint: str = DEFAULT_REDIRECT_HINT,
    max_response_bytes: int | None = None,
    check_upload: Callable[[], None] | None = None,
):
    """Return a fully read REST response with one budget for headers and body.

    Uses the system trust store and `RedirectGuard`, and refuses a header value
    that cannot be sent (a key pasted with a line break or a non-ASCII
    character) before anything goes out, without printing it. Responses and
    HTTP errors own no live connection when returned to the provider.

    A request without a User-Agent gets the app's: urllib's own
    `Python-urllib/3.x` is refused by Groq's edge with HTTP 403 before the
    request reaches the API.
    """
    if not request.has_header("User-agent"):
        request.add_header("User-Agent", APP_USER_AGENT)
    for _name, value in request.header_items():
        if header_value_unsafe(str(value)):
            raise TranscriptionError(
                f"{provider_name}: the API key contains a line break or a "
                "character that cannot be sent in an HTTP header (such as a "
                "non-breaking space or a typographic quote). Remove it and "
                "paste the key again."
            )
    if check_upload is not None and request.data is not None:
        request = _checked_upload(request, check_upload)
    timeout_message = f"{provider_name} request timed out after {timeout:g} seconds."
    with SocketDeadline(timeout, timeout_message) as deadline:
        opener = urllib.request.build_opener(
            _DeadlineHTTPHandler(deadline),
            _DeadlineHTTPSHandler(deadline, context=create_ssl_context()),
            RedirectGuard(provider_name, redirect_hint),
        )
        try:
            with opener.open(request, timeout=deadline.remaining()) as response:
                payload = response.read(max_response_bytes)
                deadline.remaining()
                return urllib.response.addinfourl(
                    io.BytesIO(payload), response.headers, response.url, response.code
                )
        except urllib.error.HTTPError as error:
            with error:
                # Status remains useful when the server does not finish its
                # error body. Drop partial bytes just as for other read errors.
                try:
                    payload = error.read(_MAX_ERROR_BODY_BYTES + 1)
                    deadline.remaining()
                except (OSError, http.client.HTTPException):
                    payload = b""
                # The standard phrase of the status, never the server's: a
                # status line may say `400 Bad key <key>`, and this error is
                # what every engine chains its redacted one from, so a logged
                # traceback must hold no text the server chose.
                failure = urllib.error.HTTPError(
                    error.url,
                    error.code,
                    http.client.responses.get(error.code, _UNKNOWN_STATUS_PHRASE),
                    error.headers,
                    io.BytesIO(payload),
                )
        except (OSError, http.client.HTTPException) as error:
            # urllib wraps timeouts during connection setup as URLError. A
            # Windows wait can time out just before the monotonic deadline.
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            if isinstance(reason, TimeoutError):
                raise TimeoutError(timeout_message) from error
            # `BadStatusLine(line)` and `UnknownProtocol(version)` hold the
            # bytes the server wrote, as a status line may echo the key: the
            # same class with a fixed text. (A `RemoteDisconnected` has a
            # fixed text of its own.) Nothing in the handler may raise first
            # (the deadline check would make the raw error its context).
            if isinstance(error, http.client.BadStatusLine) and not isinstance(
                error, http.client.RemoteDisconnected
            ):
                failure = http.client.BadStatusLine(_MALFORMED_STATUS_LINE)
            elif isinstance(error, http.client.UnknownProtocol):
                failure = http.client.UnknownProtocol(_UNKNOWN_HTTP_VERSION)
            else:
                # An interrupted socket can signal EOF, not a TimeoutError.
                deadline.remaining()
                raise
        # Raised outside the handlers: the raw error the server's bytes came
        # in is neither the cause nor the context of what the caller gets.
        raise failure from None
