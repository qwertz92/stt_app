"""ModelScope mirror fallback for model downloads.

Some corporate proxies (e.g. Zscaler) block Hugging Face wholesale under a
"Generative AI and ML Applications" category rule. When that happens every
Hugging Face download fails before a single byte arrives, and the app cannot
fetch local transcription models at all.

Alibaba's ModelScope mirrors the same `onnx-community/…`, `Systran/…` and
related repositories under identical repo IDs and serves the large LFS weights
from its own CDN instead of redirecting back to Hugging Face. It is a separate
domain that is typically not caught by the same category block, so it works as
a fallback source. It runs two sites with separate accounts and catalogues,
`modelscope.cn` and `modelscope.ai` (`modelscope.com` redirects to `.cn`).
Which a model may use is decided in one place, `modelscope_endpoints`: a model
whose files are hash-checked asks `.cn`, then `.ai`; any other asks `.cn` only.

This module implements a minimal, dependency-free downloader (stdlib only) that:

* finds the host that holds an unchecked model's repository (`find_repo`),
* lists a repo's files through the ModelScope API,
* filters them with the same ``allow_patterns`` the Hugging Face paths use,
* downloads them (resumable, size- and checksum-verified) into either
  - a flat repo folder (ONNX / Nemotron models, which the app loads from a
    plain directory), or
  - the Hugging Face hub cache ``models--<repo>/snapshots/<rev>`` layout
    (faster-whisper models, which are loaded through ``huggingface_hub``),
* or, for a pinned model, tries one copy after another until one whose files
  all match is installed (`install_verified_copy`): exactly the expected files
  are fetched, the SHA-256 of each one's bytes on disk is compared with the
  expected table, and none is published until all of them matched.
"""

from __future__ import annotations

import fnmatch
import hashlib
import http.client
import json
import logging
import os
import re
import stat
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

from ..config import DOC_MODELS_PATH

if TYPE_CHECKING:
    from ..config import PinnedFile

logger = logging.getLogger(__name__)

# The two ModelScope sites. They hold different catalogues: `.cn` mirrors many
# upstream repositories under their Hugging Face names, and the owner's own
# copies of Parakeet v3 and Fluid Speech Pro exist on `.ai` only (checked
# 2026-12-08), where every upstream name was unregistered.
UPSTREAM_MIRROR_ENDPOINT = "https://www.modelscope.cn"
OWNER_COPIES_ENDPOINT = "https://www.modelscope.ai"
# Set to one HTTPS endpoint, it is the only host asked, for every model: for a
# company mirror, for testing, or to keep the app off ModelScope's own sites.
ENDPOINT_OVERRIDE_ENV = "STT_APP_MODELSCOPE_ENDPOINT"
# What the override must be (`_validated_endpoint`), in every text refusing it.
_ENDPOINT_RULE = (
    "an HTTPS URL without credentials, a query, a fragment, spaces, control "
    "characters or characters outside ASCII (a host name in its ASCII form, "
    "such as xn--bcher-kva.example), with a numeric port if any"
)

# ModelScope's default branch is "master" (not "main").
DEFAULT_REVISION = "master"

_CHUNK_BYTES = 1 << 20

# Partial transfers get a suffix of our own. ``huggingface_hub`` uses
# ``.incomplete`` for the very same destinations, and resuming one of those as
# if it were ours corrupts the result -- see ``_discard_foreign_partials``.
_PARTIAL_SUFFIX = ".ms-part"
_FOREIGN_PARTIAL_SUFFIXES = (".incomplete",)
# An installed file waits under this name while its verified replacement
# moves in (`_publish_all`).
_SET_ASIDE_SUFFIX = ".ms-old"

ProgressCallback = Callable[[str], None]


class ModelScopeError(RuntimeError):
    """Raised when a ModelScope listing or download cannot be completed."""


class HostUnreachable(ModelScopeError):
    """The host gave no usable answer: no connection, TLS, a timeout, an HTTP
    error other than 404, a broken HTTP answer or one that is not JSON. Not
    evidence that it lacks a copy."""


class RepoMissing(ModelScopeError):
    """The host answered that it has no such repository (HTTP 404, or
    `Success: false`). A listing it did send but that is unusable is a plain
    `ModelScopeError`, so it is never reported as a copy that does not exist."""


class TransferInterrupted(ModelScopeError):
    """The transfer of a file failed on the way: an HTTP error status other
    than 404, a network error, a broken HTTP answer, or fewer bytes than the
    answer announced. The partial is kept for a resume. A wrong file (all
    announced bytes came, but the size or hash is wrong) is a plain
    `ModelScopeError` and its partial is deleted."""


class ChecksumMismatch(ModelScopeError):
    """A file's locally computed SHA-256 differs from the expected one."""


class _ResumeRefused(ModelScopeError):
    """The host cannot resume this file: it answered a request for a range
    with a 416, or with a 206 whose Content-Range cannot be read or is not
    the range asked for. Nothing of the answer was written; `_download_file`
    fetches the file from byte 0 instead."""


class PublishBlocked(ModelScopeError):
    """Every file was verified, but one could not be put in place (on Windows,
    a file a loaded model holds open). The verified files stay, so the next
    run publishes without fetching. No installed file was changed, unless
    the undo could not put every file back; the text then says so."""


class UndoUnfinished(ModelScopeError):
    """The repair at the start of a pinned model's download
    (`restore_before_download`) could not put back an old file a killed
    publication set aside, so the folder holds neither install. No source is
    asked: Hugging Face would write new files beside the old ones the next
    repair puts back. The next download finishes the undo."""


# The most requests for one file one copy can cost within one attempt, and
# the bound of `_download_file`'s loop: one that resumes what an earlier copy
# or run left, and, when the host cannot resume it or the finished file fails
# its hash, one more from byte 0. Copies are a finite list (hosts x repository
# names) walked once, so an attempt costs at most this times the number of
# copies, and nothing retries without bound.
MAX_FETCHES_PER_COPY = 2


# What a host failing looks like from urllib: `URLError` (and `HTTPError`),
# `OSError` (timeouts, resets), and `http.client.HTTPException` -- a broken
# answer (`IncompleteRead`, `BadStatusLine`), which is neither of the others.
_NETWORK_ERRORS = (urllib.error.URLError, OSError, http.client.HTTPException)


def _error_text(exc: BaseException) -> str:
    """`BadStatusLine: garbage`: some of these say little without their type."""
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def without_full_stop(text: object) -> str:
    """`text` without its closing full stop, for a sentence that ends itself:
    an error's own text often ends in one, and two in a row read as a typo."""
    return str(text).rstrip().rstrip(".")


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects that would downgrade a model download to plaintext."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                "ModelScope redirected to a non-HTTPS URL.",
                headers,
                fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_HTTPS_OPENER = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
_CONTENT_RANGE_PATTERN = re.compile(r"^bytes (\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


# Ends every model's switched-off error, so each points to what to do.
SWITCHED_OFF_TEXT = (
    "The ModelScope fallback is switched off (STT_APP_DISABLE_MODELSCOPE), so "
    f"no mirror was asked. See {DOC_MODELS_PATH}."
)


def modelscope_fallback_enabled() -> bool:
    """Return True unless the user explicitly disabled the ModelScope fallback."""
    flag = os.environ.get("STT_APP_DISABLE_MODELSCOPE", "").strip().lower()
    return flag not in {"1", "true", "yes", "on"}


def override_endpoint() -> str:
    """`STT_APP_MODELSCOPE_ENDPOINT` as set, or "" (read at call time)."""
    return os.environ.get(ENDPOINT_OVERRIDE_ENV, "").strip().rstrip("/")


def modelscope_endpoints(*, hash_checked: bool) -> tuple[str, ...]:
    """The hosts a model may be fetched from, in the order they are asked.

    The one place that decides it. A model whose files are checked against
    `config.PINNED_MODEL_FILES` (`hash_checked`) may use any host, because
    the hash decides what is installed, not the host: modelscope.cn, then
    modelscope.ai. Any other model is trusted on the host's own listing, so it
    asks modelscope.cn only, where its upstream name is mirrored; on .ai those
    names were free for anyone to register (2026-12-08). The override is the
    user's own choice and is the only host asked, for every model.
    """
    override = override_endpoint()
    if override:
        return (override,)
    if hash_checked:
        return (UPSTREAM_MIRROR_ENDPOINT, OWNER_COPIES_ENDPOINT)
    return (UPSTREAM_MIRROR_ENDPOINT,)


def host_label(endpoint: str) -> str:
    """`modelscope.ai` for `https://www.modelscope.ai`: what a person reads.

    The host name only, never the endpoint as given: an override may carry
    credentials, a query or a fragment, and this label is what every text and
    log line shows.
    """
    try:
        host = urllib.parse.urlsplit(str(endpoint)).hostname
    except ValueError:
        host = None
    return host.removeprefix("www.") if host else "an address that is not a URL"


@dataclass(frozen=True)
class MirrorCopy:
    """A repository on one ModelScope host that the download will use."""

    endpoint: str
    repo_id: str

    @property
    def host(self) -> str:
        return host_label(self.endpoint)


# What `urlsplit` lets through and a request cannot carry: a space or a
# control character (`http.client` raises `InvalidURL` quoting the path, and
# `urlsplit` silently drops a tab, CR or LF), a character that is not ASCII in
# the path (`UnicodeEncodeError`), and `?` or `#`, which an empty query or
# fragment leaves behind and the request paths would then be appended after.
# A host name outside ASCII could be carried (urllib encodes it as IDNA), but
# one rule for the whole string is simpler: such a host has to be written in
# its ASCII (punycode) form, `xn--bcher-kva.example` for `bücher.example`.
_ENDPOINT_UNSAFE = re.compile(r"[\x00-\x20\x7f-\U0010ffff?#]")


def _validated_endpoint(endpoint: str) -> str:
    endpoint = str(endpoint or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(endpoint)
        _ = parsed.port  # raises for a port that is not a number
    except ValueError:
        # "Invalid IPv6 URL", "Port could not be cast...": not a URL (the
        # empty split below refuses it), and its text would show the value.
        parsed = urllib.parse.urlsplit("")
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or _ENDPOINT_UNSAFE.search(endpoint)
    ):
        raise ModelScopeError(f"ModelScope endpoint must be {_ENDPOINT_RULE}.")
    return endpoint


def _validated_revision(revision: str) -> str:
    value = str(revision or "").strip()
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ModelScopeError(f"Unsafe ModelScope revision '{revision}'.")
    return value


def _validated_repo_path(path: str) -> PurePosixPath:
    """Return a normalized repository-relative path or reject it.

    ModelScope's file listing is remote input. Repository paths use POSIX
    separators, so accepting Windows separators would make traversal checks
    platform-dependent on the Windows production build.
    """
    value = str(path or "")
    windows_path = PureWindowsPath(value)
    posix_path = PurePosixPath(value)
    if (
        not value
        or "\x00" in value
        or "\\" in value
        or value.startswith("/")
        or windows_path.drive
        or windows_path.root
        or posix_path.is_absolute()
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or posix_path.as_posix() != value
    ):
        raise ModelScopeError(f"Unsafe ModelScope repository path '{value}'.")
    return posix_path


def _contained_destination(root: Path, repo_path: str) -> Path:
    relative = _validated_repo_path(repo_path)
    resolved_root = root.resolve(strict=False)
    candidate = resolved_root.joinpath(*relative.parts).resolve(strict=False)
    if not candidate.is_relative_to(resolved_root):
        raise ModelScopeError(
            f"ModelScope repository path escapes the destination: '{repo_path}'."
        )
    return candidate


def _api_files_url(repo_id: str, revision: str, endpoint: str) -> str:
    endpoint = _validated_endpoint(endpoint)
    encoded_repo = urllib.parse.quote(repo_id, safe="/")
    query = urllib.parse.urlencode(
        {"Revision": _validated_revision(revision), "Recursive": "true"},
        quote_via=urllib.parse.quote,
    )
    return f"{endpoint}/api/v1/models/{encoded_repo}/repo/files?{query}"


def _revisions_url(repo_id: str, endpoint: str) -> str:
    endpoint = _validated_endpoint(endpoint)
    encoded_repo = urllib.parse.quote(repo_id, safe="/")
    return f"{endpoint}/api/v1/models/{encoded_repo}/revisions"


def _resolve_url(repo_id: str, revision: str, path: str, endpoint: str) -> str:
    endpoint = _validated_endpoint(endpoint)
    encoded_repo = urllib.parse.quote(repo_id, safe="/")
    encoded_revision = urllib.parse.quote(_validated_revision(revision), safe="")
    safe_path = _validated_repo_path(path)
    encoded_path = "/".join(
        urllib.parse.quote(part, safe="") for part in safe_path.parts
    )
    return f"{endpoint}/models/{encoded_repo}/resolve/{encoded_revision}/{encoded_path}"


def _open(url: str, headers: dict[str, str] | None = None, timeout: float = 60):
    if urllib.parse.urlsplit(url).scheme.lower() != "https":
        raise ModelScopeError("ModelScope requests require HTTPS.")
    request = urllib.request.Request(url, headers=headers or {})
    return _HTTPS_OPENER.open(request, timeout=timeout)


def _endpoint_or_upstream(endpoint: str | None) -> str:
    # Without an explicit host, a request goes where an unchecked model may go.
    return endpoint if endpoint else modelscope_endpoints(hash_checked=False)[0]


def repo_available(
    repo_id: str,
    revision: str = DEFAULT_REVISION,
    timeout: float = 15,
    *,
    endpoint: str | None = None,
) -> bool:
    """Best-effort check whether one ModelScope host has ``repo_id``.

    Never raises; returns False on any network or parsing error so callers can
    use it as a cheap guard before attempting a fallback download.
    """
    try:
        url = _revisions_url(repo_id, _endpoint_or_upstream(endpoint))
        with _open(url, timeout=timeout) as response:
            data = json.load(response)
    except (ModelScopeError, ValueError, *_NETWORK_ERRORS):
        return False
    return isinstance(data, dict) and bool(data.get("Success"))


def find_repo(
    repo_id: str, attempts: list[CopyAttempt] | None = None
) -> MirrorCopy | None:
    """The host that has `repo_id`, for a model nothing hash-checks.

    Asks only `modelscope_endpoints(hash_checked=False)`: modelscope.cn, or
    the override. None when it does not have it or cannot be reached; what
    each host did is appended to `attempts`, so a text can name exactly the
    hosts that were asked.
    """
    for endpoint in modelscope_endpoints(hash_checked=False):
        try:
            _validated_endpoint(endpoint)
        except ModelScopeError:
            refused = _refused_override(repo_id)
            if attempts is not None:
                attempts.append(refused)
            continue
        host = host_label(endpoint)
        if repo_available(repo_id, endpoint=endpoint):
            return MirrorCopy(endpoint, repo_id)
        logger.info("modelscope_repo_missing host=%s repo=%s", host, repo_id)
        if attempts is not None:
            attempts.append(CopyAttempt(host, repo_id, "absent", ""))
    return None


@dataclass(frozen=True)
class CopyAttempt:
    """One host or copy asked for a model, and why it was not used."""

    # `host_label`, never the endpoint as given; for a refused override the
    # variable's name (`_refused_override`), nothing of its value
    host: str
    repo_id: str
    # "refused", "unreachable", "missing", "absent" (no copy, or no answer:
    # the unchecked lookup cannot tell), "differs", "interrupted" or "failed"
    outcome: str
    detail: str

    def describe(self) -> str:
        where = f"{self.host} ({self.repo_id})"
        detail = without_full_stop(self.detail)  # the sentence ends after it
        if self.outcome == "refused":
            return (
                f"{ENDPOINT_OVERRIDE_ENV} is not {_ENDPOINT_RULE}, so it was not asked"
            )
        if self.outcome == "unreachable":
            return f"{self.host} could not be reached ({self.detail})"
        if self.outcome == "missing":
            return f"{where} does not exist"
        if self.outcome == "absent":
            return f"{where} has no copy or could not be reached"
        if self.outcome == "differs":
            return f"{where} lists other files than the commit ({self.detail})"
        if self.outcome == "interrupted":
            return f"{where} was interrupted: {detail}"
        return f"{where} failed: {detail}"


def _refused_override(repo_id: str) -> CopyAttempt:
    """The override failed `_validated_endpoint` (the built-in hosts cannot).
    Nothing of its value is shown or logged, not even what `urlsplit` reads
    as its host: a user name, a space or a line separator can sit there."""
    logger.warning("modelscope_endpoint_refused variable=%s", ENDPOINT_OVERRIDE_ENV)
    return CopyAttempt(ENDPOINT_OVERRIDE_ENV, repo_id, "refused", "")


def describe_attempts(attempts: Iterable[CopyAttempt]) -> str:
    """What each host did, in order; "no ModelScope host was asked" if none."""
    text = "; ".join(attempt.describe() for attempt in attempts)
    return text or "no ModelScope host was asked"


def unchecked_miss_text(attempts: Iterable[CopyAttempt]) -> str:
    """What `find_repo` found for a model nothing hash-checks: a sentence
    naming only the hosts that were really asked."""
    note = ""
    if not override_endpoint():
        host = host_label(UPSTREAM_MIRROR_ENDPOINT)
        note = f" (only {host} is asked for a model the app does not hash-check)"
    return f"On ModelScope: {describe_attempts(attempts)}{note}."


class NoVerifiedCopy(ModelScopeError):
    """No host installed a copy that matched; `attempts` says what each did.

    `kept_partials`: the model's files that wait at their `.ms-part` names
    (verified, or cut off on the way), so the next run resumes them.
    """

    def __init__(
        self, attempts: Iterable[CopyAttempt], *, kept_partials: Iterable[str] = ()
    ) -> None:
        self.attempts = tuple(attempts)
        self.kept_partials = tuple(kept_partials)
        super().__init__(describe_attempts(self.attempts))

    @property
    def any_reached(self) -> bool:
        """Whether some host answered at all (a copy exists, or does not)."""
        return any(
            a.outcome in {"missing", "differs", "interrupted", "failed"}
            for a in self.attempts
        )


def install_verified_copy(
    repo_ids: Iterable[str],
    dest_dir: str | Path,
    expected: Mapping[str, PinnedFile],
    *,
    on_copy: Callable[[MirrorCopy], None] | None = None,
) -> MirrorCopy:
    """Install a pinned model from the first copy whose bytes all match.

    Asks `modelscope_endpoints(hash_checked=True)` host by host, each for
    every name in `repo_ids`. A copy whose listing lacks a file or reports
    another size, or another hash where it reports one, is passed over before
    a byte is fetched: the reported hash cannot vouch for a copy, only rule
    one out. A host that cannot be reached is skipped with all its names.

    A copy whose transfer fails moves on to the next copy, whatever the
    failure. What arrived stays at the `.ms-part` names: every copy must hold
    the commit's bytes, so a file verified from one copy, or the prefix one
    copy delivered before it was cut off, serves the next copy as well, and
    the SHA-256 of each finished file against `expected` decides. Only a
    wrong file (all its announced bytes came, but its size or hash is wrong)
    loses its partial, where it is detected. The work is bounded: see
    `MAX_FETCHES_PER_COPY`.

    `on_copy` hears each copy before it is fetched (the status line's host).
    Raises `NoVerifiedCopy` naming every host and copy and what each did, or
    `PublishBlocked` when the verified files could not be put in place.
    """
    candidates = tuple(repo_ids)
    dest = Path(dest_dir)
    attempts: list[CopyAttempt] = []
    for endpoint in modelscope_endpoints(hash_checked=True):
        try:
            _validated_endpoint(endpoint)
        except ModelScopeError:
            attempts.append(_refused_override(""))
            continue
        host = host_label(endpoint)
        for repo_id in candidates:
            attempt = _check_listing(endpoint, repo_id, expected)
            if attempt is not None:
                attempts.append(attempt)
                logger.info(
                    "modelscope_copy_%s host=%s repo=%s detail=%s",
                    attempt.outcome,
                    host,
                    repo_id,
                    attempt.detail,
                )
                if attempt.outcome == "unreachable":
                    break  # the host failed, not the name: its other names would too
                continue
            copy = MirrorCopy(endpoint, repo_id)
            if on_copy is not None:
                on_copy(copy)
            try:
                _download_verified_files(copy, dest, expected)
            except PublishBlocked:
                raise  # not this copy's fault: the next would end the same way
            except ModelScopeError as exc:
                outcome = (
                    "interrupted" if isinstance(exc, TransferInterrupted) else "failed"
                )
                attempts.append(CopyAttempt(host, repo_id, outcome, str(exc)))
                logger.warning(
                    "modelscope_copy_%s host=%s repo=%s error=%s",
                    outcome,
                    host,
                    repo_id,
                    exc,
                )
                continue
            return copy
    raise NoVerifiedCopy(attempts, kept_partials=_partials_left(dest, expected))


def _check_listing(
    endpoint: str, repo_id: str, expected: Mapping[str, PinnedFile]
) -> CopyAttempt | None:
    """None when the listing has every expected file at its size and, where
    the host reports one, its hash; otherwise why the copy is passed over."""
    host = host_label(endpoint)
    try:
        listed = list_repo_files(repo_id, endpoint=endpoint)
    except HostUnreachable as exc:
        cause = exc.__cause__
        detail = _error_text(cause) if cause is not None else str(exc)
        return CopyAttempt(host, repo_id, "unreachable", detail)
    except RepoMissing as exc:
        return CopyAttempt(host, repo_id, "missing", str(exc))
    except ModelScopeError as exc:  # a listing that came but cannot be used
        return CopyAttempt(host, repo_id, "failed", str(exc))
    listing = {path: (size, digest) for path, size, digest in listed}
    differing = [
        path
        for path, pinned in expected.items()
        if path not in listing
        or listing[path][0] != pinned.size
        or listing[path][1] not in (None, pinned.sha256)
    ]
    if differing:
        shown = ", ".join(differing[:4])
        if len(differing) > 4:
            shown = f"{shown} and {len(differing) - 4} more"
        return CopyAttempt(host, repo_id, "differs", shown)
    return None


def list_repo_files(
    repo_id: str,
    revision: str = DEFAULT_REVISION,
    timeout: float = 30,
    *,
    endpoint: str | None = None,
) -> list[tuple[str, int, str | None]]:
    """Return ``[(relative_path, size_bytes, sha256_or_None), …]`` for the repo.

    The checksum is what lets a download prove it transferred the bytes it
    meant to; ModelScope omits it for some entries, hence the ``None``.

    A 404 or `Success: false` (ModelScope's answers for a repository it does
    not have) raises `RepoMissing`; an unusable listing raises
    `ModelScopeError`; any other failure to get an answer raises
    `HostUnreachable`, so a blocked host is never reported as one without a
    copy.
    """
    url = _api_files_url(repo_id, revision, _endpoint_or_upstream(endpoint))
    try:
        with _open(url, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RepoMissing(
                f"ModelScope does not host '{repo_id}' (HTTP 404)."
            ) from exc
        raise HostUnreachable(
            f"ModelScope file listing failed for '{repo_id}': {exc}"
        ) from exc
    except (ValueError, *_NETWORK_ERRORS) as exc:
        raise HostUnreachable(
            f"ModelScope file listing failed for '{repo_id}': {_error_text(exc)}"
        ) from exc
    if not isinstance(data, dict) or not data.get("Success"):
        raise RepoMissing(
            f"ModelScope does not host '{repo_id}' at revision '{revision}'."
        )
    data_payload = data.get("Data", {})
    entries = data_payload.get("Files", []) if isinstance(data_payload, dict) else []
    if not isinstance(entries, list):
        raise ModelScopeError(
            f"ModelScope repo '{repo_id}' returned an invalid file listing."
        )
    files: list[tuple[str, int, str | None]] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("Type") != "blob":
            continue
        raw_path = entry.get("Path")
        if not isinstance(raw_path, str):
            raise ModelScopeError(
                f"ModelScope repo '{repo_id}' returned an invalid file path."
            )
        path = _validated_repo_path(raw_path).as_posix()
        size = entry.get("Size")
        # A JSON integer, as ModelScope sends it (checked 2026-12-08). A
        # missing or null size is not 0: an empty file is installed without a
        # request, so reading it as 0 would put an empty file in its place.
        if not isinstance(size, int) or isinstance(size, bool):
            raise ModelScopeError(f"ModelScope returned an invalid size for '{path}'.")
        if size < 0:
            raise ModelScopeError(f"ModelScope returned a negative size for '{path}'.")
        files.append((path, size, _normalized_sha256(entry.get("Sha256"))))
    if not files:
        raise ModelScopeError(f"ModelScope repo '{repo_id}' returned no files.")
    return files


def _matches(path: str, allow_patterns: tuple[str, ...] | list[str] | None) -> bool:
    if not allow_patterns:
        return True
    return any(fnmatch.fnmatch(path, pattern) for pattern in allow_patterns)


def _normalized_sha256(raw: object) -> str | None:
    """Return a lowercase hex SHA-256, or ``None`` when ModelScope omits it."""
    if not isinstance(raw, str):
        return None
    value = raw.strip().lower()
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        return None
    return value


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(_CHUNK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def _discard_foreign_partials(dest: Path) -> None:
    """Remove partial files this module did not create.

    ``huggingface_hub`` parks its own aborted downloads next to the destination
    as ``<name>.incomplete``. That is the same place -- and, historically, the
    same name -- this module used, so a Hugging Face download that a corporate
    proxy cut short used to be picked up here as a resumable ModelScope
    transfer. The mirror then issued a ranged request and *appended* its bytes
    to somebody else's prefix, producing a file of exactly the right length
    whose contents were two different downloads glued together. Size alone
    cannot detect that, which is why the checksum below exists and why these
    files are deleted rather than resumed.
    """
    for suffix in _FOREIGN_PARTIAL_SUFFIXES:
        candidate = dest.with_name(f"{dest.name}{suffix}")
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            continue


def _download_file(
    repo_id: str,
    revision: str,
    path: str,
    dest: Path,
    size: int,
    progress: ProgressCallback | None = None,
    sha256: str | None = None,
    *,
    endpoint: str | None = None,
    publish: bool = True,
) -> bool:
    """Fetch one file to `dest`; True when it waits at its partial name.

    With `publish=False` (`_download_verified_files`) the verified bytes stay
    in the `.ms-part` file for the caller to publish once every file of the
    model has matched, and a file already at `dest` is never touched unless
    it is the verified one: replacing it is the publication's job.
    """
    _validated_repo_path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _discard_foreign_partials(dest)
    incomplete = dest.with_name(f"{dest.name}{_PARTIAL_SUFFIX}")
    expected_size = int(size)
    if expected_size < 0:
        raise ModelScopeError(f"ModelScope returned a negative size for '{path}'.")

    try:
        # A staged download leaves a differing file at `dest` to the
        # publication, which replaces it only once the whole model matched.
        if dest.exists():
            final_size = dest.stat().st_size
            if final_size == expected_size and (
                not sha256 or _file_sha256(dest) == sha256
            ):
                # A published file of the right length is not proof of a clean
                # one: the append bug this module now guards against produced
                # exactly that. Re-verify when a digest is available so an
                # already-corrupt file heals instead of being trusted forever.
                incomplete.unlink(missing_ok=True)
                return False
            if not publish:
                pass  # see above: the publication replaces it
            elif final_size == expected_size:
                dest.unlink()
            elif sha256 and final_size < expected_size and not incomplete.exists():
                # An older version of this module published its partials at
                # the final name, so a short file there may be a resumable
                # prefix of ours. It may equally be somebody else's truncated
                # file: unlike a `.ms-part`, nothing about the final name says
                # we wrote it, because we only ever publish complete, verified
                # files there. Appending to a foreign prefix yields a file of
                # exactly the right length holding two different downloads --
                # the corruption `_discard_foreign_partials` exists for -- and
                # only the digest can detect it. So adopt it when ModelScope
                # published a digest for this entry, and start from zero when
                # it did not (it omits one for some entries).
                os.replace(dest, incomplete)
            else:
                dest.unlink()

        have = incomplete.stat().st_size if incomplete.exists() else 0
        # A partial carrying our own suffix was written by this module, so
        # resuming it is sound even when ModelScope publishes no digest for the
        # file. Refusing to resume without one would throw away multi-GB
        # transfers on exactly the flaky, proxied links that need resume most;
        # the corruption this module guards against came from resuming a
        # *foreign* prefix, which the suffix and _discard_foreign_partials now
        # rule out. A transfer that ended with the wrong size or failed its
        # hash deletes its partial (`_fetch_and_finish`), so only a merely
        # interrupted one is ever resumed.
        if have > expected_size:
            incomplete.unlink()
            have = 0
    except OSError as exc:
        raise ModelScopeError(
            f"ModelScope download could not prepare '{path}': {exc}"
        ) from exc

    def fetch(start: int) -> bool:
        return _fetch_and_finish(
            _resolve_url(repo_id, revision, path, _endpoint_or_upstream(endpoint)),
            path,
            incomplete,
            dest,
            start,
            expected_size,
            sha256,
            publish,
        )

    start, fetches = have, 0
    while True:
        fetches += 1
        try:
            return fetch(start)
        except (_ResumeRefused, ChecksumMismatch) as exc:
            # Only a fetch that resumed gets another, from the first byte:
            # the host cannot resume this file (nothing was written, and the
            # fetch from 0 replaces the partial), or the partial was not a
            # prefix of it (the check deleted it).
            if start == 0 or fetches >= MAX_FETCHES_PER_COPY:
                raise
            reason = "resume_refused" if isinstance(exc, _ResumeRefused) else "rejected"
            logger.warning("modelscope_partial_%s path=%s", reason, path)
            start = 0
        except OSError as exc:
            # The transfer's own errors are `TransferInterrupted` already;
            # this is the disk (the size check, the hash, the publication):
            # a `ModelScopeError`, so a caller moves on to the next copy.
            raise ModelScopeError(
                f"ModelScope download could not finish '{path}' on disk: "
                f"{_error_text(exc)}"
            ) from exc


def _fetch_and_finish(
    url: str,
    path: str,
    incomplete: Path,
    dest: Path,
    have: int,
    expected_size: int,
    sha256: str | None,
    publish: bool,
) -> bool:
    """Bring `incomplete` from `have` bytes to the whole file and verify it.

    Compares what arrived with what the answer itself announced (its
    Content-Length, or the span of a 206's Content-Range). Fewer bytes than
    announced is an interrupted transfer: `http.client` reports a connection
    closed mid-body (a FIN, or over TLS an RST) as a short read, not an
    exception, and the bytes that came are kept for a resume
    (`TransferInterrupted`). So is an HTTP error status other than 404, a
    network error and a broken HTTP answer. An answer that announces another
    length than the file's, or delivered everything it announced and still
    has the wrong size, is a wrong file (a proxy's error page, another
    object): its partial is deleted, so no later run appends to it. An answer
    without a length cannot be told from a cut one; one that ends short is
    taken for a wrong file, the side on which nothing is glued together, and
    so is one cut by a network error when the file has no checksum either. A
    resume answered with a 416, or with a 206 whose Content-Range cannot be
    read or is not the range asked for, writes nothing and raises
    `_ResumeRefused`: this host cannot resume the file.
    """
    if have == expected_size:
        if not expected_size:
            incomplete.touch()  # an empty file: nothing to fetch, nothing written
        return _finish_download(incomplete, dest, path, expected_size, sha256, publish)
    resuming = have > 0
    headers = {"Range": f"bytes={have}-"} if resuming else {}
    overflow = False
    announced: int | None = None
    received = 0
    wrote_unvouched = False
    try:
        with _open(url, headers=headers, timeout=120) as response:
            mode = "ab" if resuming else "wb"
            status = _response_status(response)
            if resuming and status == 206:
                # Another range than the one asked for, or one that cannot be
                # read: nothing of it is written (`_ResumeRefused`).
                announced = _validate_content_range(
                    response, start=have, total=expected_size
                )
            elif status == 200:
                # A whole object: a fresh fetch, or a server that ignored Range
                # (start again through the partial instead of appending).
                have, mode = 0, "wb"
                announced = _content_length(response)
                if announced is not None and announced != expected_size:
                    incomplete.unlink(missing_ok=True)
                    raise ModelScopeError(
                        f"ModelScope answered '{path}' with {announced} bytes, want "
                        f"{expected_size} (another file, such as a proxy's page); "
                        "the partial was deleted."
                    )
            else:
                raise TransferInterrupted(
                    f"ModelScope download for '{path}' returned HTTP {status}."
                )

            wrote_unvouched = announced is None and not sha256
            with incomplete.open(mode) as handle:
                written = have
                while True:
                    chunk = response.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    if written + len(chunk) > expected_size:
                        overflow = True
                        break
                    handle.write(chunk)
                    written += len(chunk)
                    received += len(chunk)
                handle.flush()
                os.fsync(handle.fileno())
    except ModelScopeError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise ModelScopeError(
                f"ModelScope download for '{path}' failed: the file is not there "
                f"(HTTP 404)."
            ) from exc
        if exc.code == 416 and resuming:
            raise _ResumeRefused(
                f"ModelScope cannot resume '{path}' at byte {have} (HTTP 416)."
            ) from exc
        raise TransferInterrupted(
            f"ModelScope download failed for '{path}': {_error_text(exc)}"
        ) from exc
    except _NETWORK_ERRORS as exc:
        if wrote_unvouched:
            # No length to tell a cut from the whole, and no checksum to
            # catch a wrong prefix: a resume would append to bytes nothing
            # can vouch for, and the result would be installed unchecked.
            incomplete.unlink(missing_ok=True)
            raise TransferInterrupted(
                f"ModelScope download failed for '{path}': "
                f"{without_full_stop(_error_text(exc))}. The answer for '{path}' "
                "announced no length and the file has "
                "no checksum, so the partial was deleted."
            ) from exc
        raise TransferInterrupted(
            f"ModelScope download failed for '{path}': {_error_text(exc)}"
        ) from exc

    if not overflow and announced is not None and received < announced:
        raise TransferInterrupted(
            f"ModelScope download of '{path}' stopped after {received} of "
            f"{announced} announced bytes (the connection closed)."
        )
    final_size = incomplete.stat().st_size
    if overflow or final_size != expected_size:
        incomplete.unlink(missing_ok=True)
        got = f"more than {expected_size}" if overflow else str(final_size)
        raise ModelScopeError(
            f"ModelScope size mismatch for '{path}': got {got} bytes, want "
            f"{expected_size}; the partial was deleted."
        )
    return _finish_download(incomplete, dest, path, expected_size, sha256, publish)


def _content_length(response) -> int | None:
    raw = _response_header(response, "Content-Length")
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _finish_download(
    incomplete: Path,
    dest: Path,
    path: str,
    expected_size: int,
    sha256: str | None,
    publish: bool,
) -> bool:
    _verify_download(incomplete, path, expected_size, sha256)
    if not publish:
        return True
    _publish_verified(incomplete, dest, expected_size)
    return False


def _response_status(response) -> int:
    status = getattr(response, "status", None)
    if status is None:
        getcode = getattr(response, "getcode", None)
        status = getcode() if callable(getcode) else 200
    return int(status)


def _response_header(response, name: str) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    return str(getter(name, "") if callable(getter) else "").strip()


def _validate_content_range(response, *, start: int, total: int) -> int:
    raw = _response_header(response, "Content-Range")
    match = _CONTENT_RANGE_PATTERN.fullmatch(raw)
    if match is None:
        raise _ResumeRefused("ModelScope resume response has no valid Content-Range.")
    actual_start, actual_end = int(match.group(1)), int(match.group(2))
    actual_total = match.group(3)
    if (
        actual_start != start
        # The whole rest was asked for (`bytes=<start>-`): a span that ends
        # before the last byte is as unusable as one that starts elsewhere.
        or actual_end != total - 1
        or actual_total == "*"
        or int(actual_total) != total
    ):
        raise _ResumeRefused(
            "ModelScope resume response does not match the requested byte range."
        )
    return actual_end - actual_start + 1


def _verify_download(
    incomplete: Path,
    path: str,
    expected_size: int,
    sha256: str | None,
) -> None:
    if incomplete.stat().st_size != expected_size:
        raise ModelScopeError(
            f"Refusing to publish an incomplete ModelScope download for '{path}'."
        )
    # Size alone cannot tell a clean transfer from a resumed one that glued two
    # different sources together, so verify the checksum whenever one is
    # expected. A corrupt file is deleted rather than kept, otherwise the next
    # run would "resume" it and reproduce the same broken result.
    if sha256:
        actual = _file_sha256(incomplete)
        if actual != sha256:
            incomplete.unlink(missing_ok=True)
            raise ChecksumMismatch(
                f"ModelScope checksum mismatch for '{path}': the SHA-256 of the "
                f"downloaded bytes is {actual}, want {sha256}."
            )


def _publish_verified(incomplete: Path, dest: Path, expected_size: int) -> None:
    # Windows requires a writable descriptor for ``FlushFileBuffers``.
    with incomplete.open("r+b") as handle:
        os.fsync(handle.fileno())
    if incomplete.stat().st_size != expected_size:
        raise ModelScopeError(
            f"ModelScope download changed before publication for '{dest.name}'."
        )
    os.replace(incomplete, dest)
    _fsync_directory(dest.parent)


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _select_files(
    repo_id: str,
    revision: str,
    allow_patterns: tuple[str, ...] | list[str] | None,
    endpoint: str | None,
) -> list[tuple[str, int, str | None]]:
    files: list[tuple[str, int, str | None]] = []
    for entry in list_repo_files(repo_id, revision, endpoint=endpoint):
        # Older callers (and the tests) hand back ``(path, size)`` pairs; the
        # live API also carries a checksum. Accept both shapes.
        path, size = entry[0], entry[1]
        digest = _normalized_sha256(entry[2]) if len(entry) > 2 else None
        safe_path = _validated_repo_path(path).as_posix()
        if _matches(safe_path, allow_patterns):
            files.append((safe_path, int(size), digest))
    if not files:
        raise ModelScopeError(
            f"No files in '{repo_id}' matched the requested patterns."
        )
    # Smallest first: config/tokenizer land before multi-GB weights, so an
    # interrupted run leaves the cheap metadata in place for a quick resume.
    return sorted(files, key=lambda item: item[1])


def download_repo_to_dir(
    repo_id: str,
    dest_dir: str | Path,
    allow_patterns: tuple[str, ...] | list[str] | None = None,
    revision: str = DEFAULT_REVISION,
    progress: ProgressCallback | None = None,
    *,
    endpoint: str | None = None,
) -> str:
    """Flat mirror used for ONNX / Nemotron models.

    Downloads every matching file into ``dest_dir`` preserving its relative
    path (e.g. ``onnx/audio_encoder_q4.onnx_data``). Returns ``dest_dir``.
    """
    dest = Path(dest_dir)
    for path, size, digest in _select_files(
        repo_id, revision, allow_patterns, endpoint
    ):
        if progress is not None:
            progress(f"ModelScope {repo_id}: {path}")
        target = _contained_destination(dest, path)
        _download_file(
            repo_id, revision, path, target, size, progress, digest, endpoint=endpoint
        )
    return str(dest)


def _partials_left(dest: Path, expected: Mapping[str, PinnedFile]) -> tuple[str, ...]:
    """`expected`'s files that wait at their `.ms-part` names, those cut off
    on the way first: they are what a text about resuming must name."""
    cut, whole = [], []
    for path, pinned in expected.items():
        target = _contained_destination(dest, path)
        partial = target.with_name(f"{target.name}{_PARTIAL_SUFFIX}")
        try:
            size = partial.stat().st_size
        except OSError:
            continue
        (cut if size < pinned.size else whole).append(path)
    return (*cut, *whole)


def _set_aside_name(target: Path) -> Path:
    return target.with_name(f"{target.name}{_SET_ASIDE_SUFFIX}")


def _undo_publication(
    moved_in: Iterable[tuple[Path, Path]], set_aside: Iterable[tuple[Path, Path]]
) -> bool:
    """Make a publication's folder the old install again; True when it is.

    The one undo, for the roll-back of a failed publication (`_publish_all`)
    and for the repair after a crash (`restore_interrupted_publication`).
    `moved_in` holds `(final name, staged name)` of the new files at final
    names, in the order to move them back; `set_aside` holds `(set-aside
    name, final name)` of the old files.

    Two phases, in this order, because the repair tells a new file only by
    the set-aside copy beside it: first every new file leaves its final name
    (back to its `.ms-part` name), and only when none is left does any
    set-aside file return. A new file that cannot be moved stops the undo
    before any old file returns, so no old file ever stands beside a new one
    that still has its set-aside copy: a later repair would take that for a
    finished publication and delete the set-aside copy for good. Instead the
    repair finds a set-aside file whose name is empty and finishes the undo.
    A set-aside file that cannot return is skipped; the others still return.
    """
    for target, staged in moved_in:
        try:
            os.replace(target, staged)
        except OSError:
            logger.warning("modelscope_unpublish_failed path=%s", target.name)
            return False
    restored = True
    for aside, target in set_aside:
        try:
            os.replace(aside, target)
        except OSError:
            logger.warning("modelscope_set_aside_not_restored path=%s", target.name)
            restored = False
    return restored


def restore_interrupted_publication(
    dest_dir: str | Path, expected: Mapping[str, PinnedFile]
) -> Path | None:
    """Finish or undo a publication (`_publish_all`) a crash cut short.

    While a set-aside file exists, its final name holds the new file or
    nothing: the old file left that name in one rename and returns in one
    rename that also removes the set-aside name. So a set-aside file whose
    name is empty means the new files had not all moved in, and the
    publication is undone (`_undo_publication`): every new file beside a
    set-aside copy returns to its `.ms-part` name, then every set-aside file
    returns. When every set-aside file's name holds its new file, the crash
    came while the old copies were being deleted, or before a file the
    folder lacked moved in, and the old copies are deleted now.

    Idempotent: an undo cut short by a crash or a failed rename leaves a
    set-aside file whose name is empty, so the next call continues it.
    Returns that file when this call left one, else None.

    Called first in every download of a pinned model, whatever its source,
    before any request (`restore_before_download`); only under the download
    slot, never from the inventory scan, because another process may be
    publishing right then.
    """
    dest = Path(dest_dir)
    set_aside = []
    for path in expected:
        target = _contained_destination(dest, path)
        aside = _set_aside_name(target)
        if aside.exists():
            set_aside.append((aside, target))
    if all(target.exists() for _aside, target in set_aside):
        for aside, _target in set_aside:
            _delete_set_aside_or_log(aside)
        return None
    _undo_publication(
        [
            (target, target.with_name(f"{target.name}{_PARTIAL_SUFFIX}"))
            for _aside, target in set_aside
            if target.exists()
        ],
        set_aside,
    )
    return _unfinished_undo(set_aside)


def restore_before_download(
    dest_dir: str | Path, expected: Mapping[str, PinnedFile]
) -> None:
    """The repair (`restore_interrupted_publication`) every download of a
    pinned model runs before it asks any source; raise `UndoUnfinished` when
    an undo is left unfinished.

    Hugging Face writes into the same folder and knows nothing of set-aside
    copies: a new file it writes at a name the undo already put back stays,
    the next repair puts the remaining old file back beside it, and with no
    set-aside copy left the mixed folder counts as complete. A set-aside copy beside
    its file (a finished publication whose deletion failed) blocks nothing.
    """
    unfinished = restore_interrupted_publication(dest_dir, expected)
    if unfinished is not None:
        raise UndoUnfinished(
            "Nothing was downloaded, because "
            f"{_set_aside_in_use(unfinished, 'could not be put back')}"
        )


def _unfinished_undo(set_aside: Iterable[tuple[Path, Path]]) -> Path | None:
    """The first set-aside copy whose final name is empty: an undo that did
    not finish."""
    return next(
        (
            aside
            for aside, target in set_aside
            if aside.exists() and not target.exists()
        ),
        None,
    )


def _delete_set_aside(aside: Path) -> None:
    """Delete a set-aside copy. When Windows refuses because the file carries
    the read-only attribute (an old file `scripts/import_model.py` copied with
    `shutil.copy2`, which keeps it: a rename sets it aside, the deletion fails
    with WinError 5), clear the attribute and try once more. A refusal for any
    other reason (a file held open) raises as before.
    """
    try:
        aside.unlink()
    except PermissionError:
        try:
            read_only = not aside.stat().st_mode & stat.S_IWRITE
        except OSError:
            read_only = False
        if not read_only:
            raise
        os.chmod(aside, stat.S_IREAD | stat.S_IWRITE)
        aside.unlink()


def _delete_set_aside_or_log(aside: Path) -> None:
    try:
        _delete_set_aside(aside)
    except OSError:
        logger.warning("modelscope_set_aside_not_deleted path=%s", aside.name)


def _clear_earlier_set_asides(targets: Iterable[Path]) -> None:
    """Delete the set-aside copies an earlier publication left, before this
    one sets anything aside; raise `PublishBlocked` when one cannot go.

    Two passes: when any copy's final name is empty, nothing is deleted, so
    the repair finds every set-aside copy of that unfinished undo and puts the
    whole folder back (a pinned-table change between a killed publication
    and the next download stages a file whose set-aside copy, deleted first,
    the repair would then miss: the killed publication's new file stayed
    beside a restored old one).

    The repair tells a publication's files only by the set-aside copies
    beside them, so one left over from an earlier, finished publication (two
    failed deletions: its own, then the repair's) would be taken for part of
    this one if it were cut short: the repair would move that file's current
    copy away and put the stale one back. A copy whose final name is empty
    belongs to an undo that did not finish; this publication must not start
    over it either.
    """
    earlier = [(_set_aside_name(t), t) for t in targets]
    earlier = [(aside, target) for aside, target in earlier if aside.exists()]
    unfinished = _unfinished_undo(earlier)
    if unfinished is not None:  # an undo that did not finish: delete nothing
        raise _earlier_set_aside_blocks(unfinished, "could not be put back")
    for aside, _target in earlier:
        try:
            _delete_set_aside(aside)
        except OSError as exc:
            problem = f"could not be deleted ({_error_text(exc)})"
            raise _earlier_set_aside_blocks(aside, problem) from exc


def _earlier_set_aside_blocks(aside: Path, problem: str) -> PublishBlocked:
    return PublishBlocked(
        "Every file was downloaded and its SHA-256 matched, but "
        f"{_set_aside_in_use(aside, problem)} The verified files are kept, so "
        "nothing is fetched again, and the installed files were not changed."
    )


def _set_aside_in_use(aside: Path, problem: str) -> str:
    """The sentences both blocks share: which copy, what failed, what to do."""
    return (
        f"the copy '{aside.name}' an earlier download set aside {problem}. It "
        "is most likely in use: close what has the model loaded (a "
        "transcription, the benchmark) and download again."
    )


def _publish_all(
    staged: list[tuple[str, Path, Path, int]], every_target: Iterable[Path] = ()
) -> None:
    """Move every verified file into place, or change nothing.

    `every_target`: the final names of all the model's files, staged or
    kept; a set-aside copy an earlier publication left at any of them goes
    first (`_clear_earlier_set_asides`).

    A file already at a final name (an older or damaged copy) is first set
    aside, all of them before any new file moves: on Windows a file a loaded
    model holds open cannot be renamed, and finding that out before anything
    moved keeps the folder from holding files of two downloads. The new files
    then move into the freed names, and the set-aside ones are deleted.

    A new file whose name the folder lacked moves in after every replacement:
    the repair after a crash (`restore_interrupted_publication`) knows only
    the set-aside files, so it cannot take such a file back out. Moved in
    first, it stayed beside the restored old files; moved in last, a crash
    before it is undone to exactly the old folder, and a crash after it
    leaves only new files.

    A failed rename undoes the publication (`_undo_publication`), the files
    that moved in last leaving first. If one of them cannot leave, the undo
    stops there: the replaced files keep their new copies and set-aside ones,
    which the next repair settles as a finished publication, so a new file
    at a name the folder lacked never stays beside restored old files.
    """
    if staged:  # nothing to publish sets nothing aside
        _clear_earlier_set_asides(
            dict.fromkeys(
                [*(target for *_rest, target, _size in staged), *every_target]
            )
        )
    set_aside: list[tuple[Path, Path]] = []
    published: list[tuple[Path, Path]] = []
    current = ""
    try:
        for path, _incomplete, target, _size in staged:
            current = path
            if target.exists():
                aside = _set_aside_name(target)
                os.replace(target, aside)
                set_aside.append((aside, target))
        replaced = {target for _aside, target in set_aside}
        for path, incomplete, target, size in sorted(
            staged, key=lambda item: item[2] not in replaced
        ):
            current = path
            _publish_verified(incomplete, target, size)
            published.append((target, incomplete))
    except BaseException as exc:  # put back what moved, then report or re-raise
        restored = _undo_publication(reversed(published), reversed(set_aside))
        if not isinstance(exc, OSError):
            raise
        outcome = (
            ", and the installed files were not changed."
            if restored
            else ". Not every installed file could be put back either, so the "
            "model is incomplete until the next download, which repairs the "
            "folder first."
        )
        raise PublishBlocked(
            f"Every file was downloaded and its SHA-256 matched, but '{current}' "
            f"could not be replaced ({_error_text(exc)}). It is most likely in use: "
            "close what has the model loaded (a transcription, the benchmark) and "
            "download again. The verified files are kept, so nothing is fetched "
            f"again{outcome}"
        ) from exc
    for aside, _target in set_aside:
        _delete_set_aside_or_log(aside)


def _download_verified_files(
    copy: MirrorCopy,
    dest_dir: str | Path,
    expected: Mapping[str, PinnedFile],
    progress: ProgressCallback | None = None,
) -> str:
    """Install exactly `expected`'s files from `copy`, proven byte for byte.

    The pinned model's integrity boundary. Each file is fetched by its exact
    name (nothing else the copy holds is asked for), capped at the expected
    size, and its SHA-256 is computed over the bytes on disk and compared with
    `expected` -- the table generated from Hugging Face's metadata, never the
    hash the host reports. The verified bytes wait at their `.ms-part` names
    until every file has matched, and only then are all of them moved into
    place, so a mismatch leaves no file of this download at a final name: the
    model is either complete and identical to the commit, or not installed.
    A file already at its final name with the expected hash is kept.

    Raises `ModelScopeError` naming the file that differs, `TransferInterrupted`
    when a transfer failed on the way, or `PublishBlocked` (`_publish_all`).
    """
    dest = Path(dest_dir)
    staged: list[tuple[str, Path, Path, int]] = []
    targets: list[Path] = []
    for path, pinned in sorted(expected.items(), key=lambda item: item[1].size):
        if progress is not None:
            progress(f"ModelScope {copy.repo_id}: {path}")
        target = _contained_destination(dest, path)
        targets.append(target)
        if _download_file(
            copy.repo_id,
            DEFAULT_REVISION,
            path,
            target,
            pinned.size,
            progress,
            pinned.sha256,
            endpoint=copy.endpoint,
            publish=False,
        ):
            staged.append(
                (
                    path,
                    target.with_name(f"{target.name}{_PARTIAL_SUFFIX}"),
                    target,
                    pinned.size,
                )
            )
    _publish_all(staged, targets)
    return str(dest)


def download_faster_whisper_to_cache(
    repo_id: str,
    cache_dir: str | Path,
    allow_patterns: tuple[str, ...] | list[str] | None = None,
    revision: str = DEFAULT_REVISION,
    progress: ProgressCallback | None = None,
    *,
    endpoint: str | None = None,
) -> str:
    """Mirror a faster-whisper repo into the Hugging Face hub cache layout.

    Produces ``models--<org>--<name>/snapshots/<revision>/…`` plus a
    ``refs/main`` pointer so ``huggingface_hub`` (and therefore faster-whisper
    with ``local_files_only=True``) resolves it exactly like a real download.
    Returns the snapshot directory path.
    """
    folder = "models--" + repo_id.replace("/", "--")
    root = Path(cache_dir) / folder
    safe_revision = _validated_revision(revision)
    snapshot = root / "snapshots" / safe_revision
    for path, size, digest in _select_files(
        repo_id, revision, allow_patterns, endpoint
    ):
        if progress is not None:
            progress(f"ModelScope {repo_id}: {path}")
        target = _contained_destination(snapshot, path)
        _download_file(
            repo_id, revision, path, target, size, progress, digest, endpoint=endpoint
        )
    refs = root / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    ref_path = refs / "main"
    ref_incomplete = refs / "main.incomplete"
    with ref_incomplete.open("w", encoding="utf-8") as handle:
        handle.write(safe_revision)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(ref_incomplete, ref_path)
    _fsync_directory(refs)
    return str(snapshot)
