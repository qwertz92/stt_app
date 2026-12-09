"""Tests for the ModelScope mirror fallback used when Hugging Face is blocked."""

from __future__ import annotations

import os
import urllib.error

import pytest

from stt_app.config import PinnedFile
from stt_app.transcriber import local_webgpu_asr
from stt_app.transcriber import modelscope_mirror as ms


@pytest.fixture(autouse=True)
def _allow_the_mirror(monkeypatch):
    """This file tests the fallback, so the kill switch must be off.

    The suite-wide cache isolation in `conftest.py` sets
    `STT_APP_DISABLE_MODELSCOPE` because the mirror is plain urllib and does
    not read `HF_HUB_OFFLINE`; here the requests are faked, so the fallback is
    exactly what is under test.
    """
    monkeypatch.delenv("STT_APP_DISABLE_MODELSCOPE", raising=False)


def _install_weights(
    destination,
    sha256="bef57ec7f53a6d40beb640a780a639c83bc29ac8a9816f1fc6c5c6dcd93c4721",
):
    copy = ms.MirrorCopy(ms.UPSTREAM_MIRROR_ENDPOINT, "org/model")
    return ms._download_verified_files(
        copy, destination, {"weights.bin": PinnedFile(6, sha256)}
    )


class _FakeResponse:
    def __init__(self, chunks, *, status=200, headers=None):
        self._chunks = iter(chunks)
        self.status = status
        self.headers = headers or {}

    def read(self, _size=-1):
        item = next(self._chunks, b"")
        if isinstance(item, BaseException):
            raise item
        return item

    read1 = read

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_fallback_enabled_default_and_opt_out(monkeypatch):
    monkeypatch.delenv("STT_APP_DISABLE_MODELSCOPE", raising=False)
    assert ms.modelscope_fallback_enabled() is True
    for value in ("1", "true", "YES", "on"):
        monkeypatch.setenv("STT_APP_DISABLE_MODELSCOPE", value)
        assert ms.modelscope_fallback_enabled() is False


def test_modelscope_endpoint_must_use_https(monkeypatch):
    monkeypatch.setenv(ms.ENDPOINT_OVERRIDE_ENV, "http://mirror.invalid")

    with pytest.raises(ms.ModelScopeError, match="HTTPS"):
        ms.list_repo_files("org/model")


def test_all_models_use_both_hosts_unless_overridden(monkeypatch):
    monkeypatch.delenv(ms.ENDPOINT_OVERRIDE_ENV, raising=False)
    assert ms.modelscope_endpoints() == (
        "https://www.modelscope.cn",
        "https://www.modelscope.ai",
    )
    monkeypatch.setenv(ms.ENDPOINT_OVERRIDE_ENV, "https://mirror.example/")
    assert ms.modelscope_endpoints() == ("https://mirror.example",)


@pytest.mark.parametrize(
    "unsafe_path", ["../escape.bin", "C:/absolute.bin", r"..\escape.bin", "./file.bin"]
)
def test_listing_rejects_unsafe_server_paths(monkeypatch, unsafe_path):
    payload = {
        "Success": True,
        "Data": {"Files": [{"Type": "blob", "Path": unsafe_path, "Size": 6}]},
    }
    monkeypatch.setattr(ms, "_open", lambda *_a, **_k: _FakeJsonResponse(payload))
    with pytest.raises(ms.ModelScopeError, match="Unsafe ModelScope repository path"):
        ms.list_repo_files("org/model")


def test_download_completes_via_incomplete_then_atomic_replace(monkeypatch, tmp_path):
    destination = tmp_path / "models"
    target = destination / "weights.bin"
    incomplete = destination / f"weights.bin{ms._PARTIAL_SUFFIX}"
    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: _FakeResponse([b"abc", b"def"]),
    )
    replace_calls = []
    real_replace = os.replace

    def recording_replace(source, destination_path):
        replace_calls.append((source, destination_path))
        return real_replace(source, destination_path)

    monkeypatch.setattr(ms.os, "replace", recording_replace)

    assert _install_weights(destination) == str(destination)

    assert target.read_bytes() == b"abcdef"
    assert not incomplete.exists()
    assert (incomplete.resolve(), target.resolve()) in [
        (source.resolve(), destination_path.resolve())
        for source, destination_path in replace_calls
    ]


def test_interrupted_download_retains_only_resumable_incomplete_file(
    monkeypatch,
    tmp_path,
):
    destination = tmp_path / "models"
    target = destination / "weights.bin"
    incomplete = destination / f"weights.bin{ms._PARTIAL_SUFFIX}"
    # The cut answer announces its length: a lengthless one for a file
    # without a checksum loses its partial (test_modelscope_verified_copy,
    # `test_a_reset_mid_file_keeps_the_partial_only_where_something_checks_it`).
    responses = [
        _FakeResponse(
            [b"abc", OSError("connection lost")], headers={"Content-Length": "6"}
        ),
        _FakeResponse(
            [b"def"],
            status=206,
            headers={"Content-Range": "bytes 3-5/6"},
        ),
    ]
    seen_headers = []

    def fake_open(_url, headers=None, **_kwargs):
        seen_headers.append(dict(headers or {}))
        return responses.pop(0)

    monkeypatch.setattr(ms, "_open", fake_open)

    with pytest.raises(ms.ModelScopeError, match="connection lost"):
        _install_weights(destination)

    assert not target.exists()
    assert incomplete.read_bytes() == b"abc"

    _install_weights(destination)

    assert target.read_bytes() == b"abcdef"
    assert not incomplete.exists()
    assert seen_headers == [{}, {"Range": "bytes=3-"}]


def test_resume_restarts_when_server_ignores_range(monkeypatch, tmp_path):
    destination = tmp_path / "models"
    destination.mkdir()
    incomplete = destination / f"weights.bin{ms._PARTIAL_SUFFIX}"
    incomplete.write_bytes(b"abc")
    seen_headers = []

    def fake_open(_url, headers=None, **_kwargs):
        seen_headers.append(dict(headers or {}))
        return _FakeResponse([b"abcdef"], status=200)

    monkeypatch.setattr(ms, "_open", fake_open)

    _install_weights(destination)

    assert (destination / "weights.bin").read_bytes() == b"abcdef"
    assert not incomplete.exists()
    assert seen_headers == [{"Range": "bytes=3-"}]


@pytest.mark.parametrize(
    "answer",
    ["bytes 2-4/6", "bytes 0-5/6", "bytes 0-5/*", "", "416"],
    ids=["another start", "from 0", "total *", "unreadable", "416"],
)
def test_resume_rejects_mismatched_content_range(monkeypatch, tmp_path, answer):
    """The host answers the resume of a good partial with another range, one
    that cannot be read, or a 416: it cannot resume this file. None of that
    answer is written; the same copy sends the file once from byte 0, which
    replaces the partial, instead of every later run keeping the partial and
    ending the same way."""
    destination = tmp_path / "models"
    destination.mkdir()
    incomplete = destination / f"weights.bin{ms._PARTIAL_SUFFIX}"
    incomplete.write_bytes(b"abc")
    seen_headers = []

    def fake_open(url, headers=None, **_kwargs):
        seen_headers.append(dict(headers or {}))
        if not headers:
            return _FakeResponse([b"abcdef"], status=200)
        if answer == "416":
            raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable", {}, None)
        return _FakeResponse(
            [b"XXXdef"],
            status=206,
            headers={"Content-Range": answer} if answer else {},
        )

    monkeypatch.setattr(ms, "_open", fake_open)

    _install_weights(destination)

    assert (destination / "weights.bin").read_bytes() == b"abcdef"
    assert not incomplete.exists()
    assert seen_headers == [{"Range": "bytes=3-"}, {}]


def test_resume_body_shorter_than_its_range_is_kept_for_the_next_resume(
    monkeypatch,
    tmp_path,
):
    """The 206 announced bytes 3-5 and the connection closed after two of
    them: an interrupted transfer, so what came stays and the next run asks
    from byte 5."""
    destination = tmp_path / "models"
    destination.mkdir()
    incomplete = destination / f"weights.bin{ms._PARTIAL_SUFFIX}"
    incomplete.write_bytes(b"abc")
    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: _FakeResponse(
            [b"de"],
            status=206,
            headers={"Content-Range": "bytes 3-5/6"},
        ),
    )

    with pytest.raises(ms.TransferInterrupted, match="2 of 3 announced bytes"):
        _install_weights(destination)

    assert incomplete.read_bytes() == b"abcde"
    assert not (destination / "weights.bin").exists()


_ABCDEF_SHA256 = "bef57ec7f53a6d40beb640a780a639c83bc29ac8a9816f1fc6c5c6dcd93c4721"


def test_a_short_file_at_the_final_name_is_replaced_without_resuming(
    monkeypatch, tmp_path
):
    """Nothing about the final name says this module wrote the file.

    A complete, verified file is the only thing published there, so a short one
    is by definition not ours -- it can just as well be somebody else's
    truncated download. Adopting it as a resumable prefix and appending to it
    produces a file of exactly the right length holding two different
    downloads, which a size check cannot see. ModelScope omits the digest for
    some entries, and those are exactly the transfers where the splice would
    have been published unnoticed, so there the download restarts instead.
    """
    destination = tmp_path / "models"
    destination.mkdir()
    target = destination / "weights.bin"
    target.write_bytes(b"XXX")  # a foreign truncated file, not our prefix
    requests: list[dict] = []

    def _fake_open(url, headers=None, timeout=None):
        requests.append(dict(headers or {}))
        return _FakeResponse([b"abcdef"], status=200)

    monkeypatch.setattr(ms, "_open", _fake_open)

    _install_weights(destination)

    assert target.read_bytes() == b"abcdef"
    assert requests and "Range" not in requests[-1], (
        "the foreign short file was resumed instead of replaced"
    )
    assert not (destination / f"weights.bin{ms._PARTIAL_SUFFIX}").exists()


def test_default_node_path_strips_surrounding_quotes(monkeypatch, tmp_path):
    # `setx STT_APP_NODE_PATH "..."` can store the literal quotes; the resolved
    # path must not include them or subprocess fails with WinError 2.
    node = tmp_path / "node.exe"
    node.write_text("")
    monkeypatch.setenv("STT_APP_NODE_PATH", f'"{node}"')
    assert local_webgpu_asr._default_node_path() == str(node)
    monkeypatch.setenv("STT_APP_NODE_PATH", str(node))
    assert local_webgpu_asr._default_node_path() == str(node)


def test_npm_beside_node(tmp_path):
    assert local_webgpu_asr._npm_beside_node(None) is None
    node = tmp_path / "node.exe"
    node.write_text("")
    assert local_webgpu_asr._npm_beside_node(str(node)) is None
    (tmp_path / "npm.cmd").write_text("")
    assert local_webgpu_asr._npm_beside_node(str(node)) == str(tmp_path / "npm.cmd")


def test_foreign_incomplete_is_discarded_not_resumed(monkeypatch, tmp_path):
    """A Hugging Face leftover must never be treated as a resumable transfer.

    Regression test: huggingface_hub parks aborted downloads as
    ``<name>.incomplete`` in the very same directory. Resuming one of those
    appended mirror bytes onto a foreign prefix and produced a file of exactly
    the right length whose contents were two downloads glued together.
    """
    destination = tmp_path / "models"
    destination.mkdir()
    target = destination / "weights.bin"
    foreign = destination / "weights.bin.incomplete"
    foreign.write_bytes(b"XXX")

    requests: list[dict] = []

    def _capture(url, headers=None, timeout=60):
        requests.append(dict(headers or {}))
        return _FakeResponse([b"abc", b"def"])

    monkeypatch.setattr(ms, "_open", _capture)

    _install_weights(destination)

    # Whole object requested: no Range header derived from the foreign prefix.
    assert requests and "Range" not in requests[0]
    assert target.read_bytes() == b"abcdef"
    assert not foreign.exists()


def test_checksum_mismatch_rejects_and_removes_partial(monkeypatch, tmp_path):
    """Size matching is not proof of a clean transfer; the digest decides."""
    destination = tmp_path / "models"
    target = destination / "weights.bin"
    partial = destination / f"weights.bin{ms._PARTIAL_SUFFIX}"

    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: _FakeResponse([b"abc", b"def"]),
    )

    with pytest.raises(ms.ModelScopeError, match="checksum mismatch"):
        _install_weights(destination, sha256="0" * 64)

    # A file that failed verification must not survive as a resume candidate.
    assert not target.exists()
    assert not partial.exists()


def test_checksum_match_publishes_file(monkeypatch, tmp_path):
    destination = tmp_path / "models"
    target = destination / "weights.bin"

    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: _FakeResponse([b"abc", b"def"]),
    )

    _install_weights(destination)

    assert target.read_bytes() == b"abcdef"


def test_list_repo_files_exposes_checksum(monkeypatch):
    payload = {
        "Success": True,
        "Data": {
            "Files": [
                {
                    "Type": "blob",
                    "Path": "model.bin",
                    "Size": 6,
                    "Sha256": "A" * 64,
                },
                {
                    "Type": "blob",
                    "Path": "config.json",
                    "Size": 2,
                    "Sha256": "not-a-digest",
                },
            ]
        },
    }
    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: _FakeJsonResponse(payload),
    )
    files = {entry[0]: entry[2] for entry in ms.list_repo_files("org/model")}
    assert files["model.bin"] == "a" * 64
    # A malformed digest is dropped rather than trusted.
    assert files["config.json"] is None


@pytest.mark.parametrize("size", ["absent", None, True, 1.5, "6"])
def test_a_listing_without_a_whole_size_is_unusable(monkeypatch, size):
    """A missing or null size used to read as 0, and a file of size 0 now
    installs as an empty file without a request: a model nothing hash-checks
    would get an empty file in place of one the listing forgot to size."""
    entry = {"Type": "blob", "Path": "model.bin", "Sha256": None}
    if size != "absent":
        entry["Size"] = size
    payload = {"Success": True, "Data": {"Files": [entry]}}
    monkeypatch.setattr(ms, "_open", lambda *_a, **_k: _FakeJsonResponse(payload))

    with pytest.raises(ms.ModelScopeError, match=r"invalid size for 'model\.bin'"):
        ms.list_repo_files("org/model")


class _FakeJsonResponse:
    def __init__(self, payload):
        import json

        self._data = json.dumps(payload).encode("utf-8")

    def read(self, _size=-1):
        data, self._data = self._data, b""
        return data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_partial_suffix_is_distinct_from_huggingface(tmp_path):
    """The whole fix rests on not sharing a name with huggingface_hub."""
    assert ms._PARTIAL_SUFFIX != ".incomplete"
    assert ".incomplete" in ms._FOREIGN_PARTIAL_SUFFIXES
    # And the literal name, so renaming the constant cannot silently
    # reintroduce the collision.
    assert ms._PARTIAL_SUFFIX == ".ms-part"


def test_existing_destination_with_wrong_checksum_is_replaced(monkeypatch, tmp_path):
    """A published file of the right length but wrong content must not stand.

    This is the exact production state the append bug left behind: correct
    size, wrong bytes. Trusting size alone kept it forever.
    """
    destination = tmp_path / "models"
    destination.mkdir()
    target = destination / "weights.bin"
    target.write_bytes(b"XXXXXX")  # right length, wrong content

    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: _FakeResponse([b"abc", b"def"]),
    )

    _install_weights(destination)

    assert target.read_bytes() == b"abcdef"


def test_existing_destination_with_matching_checksum_is_not_refetched(
    monkeypatch, tmp_path
):
    destination = tmp_path / "models"
    destination.mkdir()
    target = destination / "weights.bin"
    target.write_bytes(b"abcdef")

    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: pytest.fail("a verified file must not refetch"),
    )

    _install_weights(destination)

    assert target.read_bytes() == b"abcdef"


def test_resume_uses_the_pinned_digest(monkeypatch, tmp_path):
    """Resume must survive for repos ModelScope publishes no checksum for.

    Dropping resume there would restart multi-GB transfers on the flaky proxied
    links that need it most.
    """
    destination = tmp_path / "models"
    destination.mkdir()
    target = destination / "weights.bin"
    partial = destination / f"weights.bin{ms._PARTIAL_SUFFIX}"
    partial.write_bytes(b"abc")

    monkeypatch.setattr(
        ms,
        "_open",
        lambda *_args, **_kwargs: _FakeResponse(
            [b"def"],
            status=206,
            headers={"Content-Range": "bytes 3-5/6"},
        ),
    )

    _install_weights(destination)

    assert target.read_bytes() == b"abcdef"
