"""A ModelScope copy of a pinned model is installed only when every file is
proven identical to the pinned Hugging Face commit. Every model asks
modelscope.cn first, then modelscope.ai.

The hosts are faked at `modelscope_mirror._open`, the one function every
ModelScope request goes through, so the listing, the lookup order, the
transfer, the local hashing and the publication all run for real.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import io
import itertools
import json
import logging
import os
import re
import shutil
import socket
import ssl
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import huggingface_hub
import pytest

from stt_app import config
from stt_app.config import (
    FLUID_SPEECH_PRO_MODEL_SIZE,
    NEMOTRON_MODEL_SIZE,
    PinnedFile,
    PinnedModelFiles,
)
from stt_app.transcriber import local_faster_whisper, local_webgpu_asr
from stt_app.transcriber import modelscope_mirror as ms

CN = "https://www.modelscope.cn"
AI = "https://www.modelscope.ai"
FLUID_HUB_REPO = "FluidVoice-Labs/fluid-speech-pro-onnx"
FLUID_AI_REPO = "qwertz92/fluid-speech-pro-onnx"

# A stand-in for the pinned commit: every file the layout requires plus the
# licence, small enough to hash in a test. The weights are the largest file,
# so they are fetched last (smallest first).
_FILES = {
    "LICENSE": b"Creative Commons Attribution 4.0",
    "config.json": b'{"model_type": "nemo-conformer-tdt", "features_size": 128}',
    "vocab.txt": b"<unk> 0\n<blk> 8192\n",
    "encoder-model.int8.onnx": b"encoder graph bytes",
    "encoder-model.int8.onnx.data": b"encoder weights " * 64,
    "decoder_joint-model.int8.onnx": b"decoder graph bytes",
    "decoder_joint-model.int8.onnx.data": b"decoder weights " * 8,
}
_REVISION = "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pinned(files: dict[str, bytes]) -> PinnedModelFiles:
    return PinnedModelFiles(
        _REVISION,
        {path: PinnedFile(len(data), _sha256(data)) for path, data in files.items()},
    )


class _Response(io.BytesIO):
    """An HTTP answer that announces its length, as every real one here does.

    `keep` makes it behave like `http.client.HTTPResponse` when the connection
    closes mid-body: `read(amt)` returns the bytes that came and then b"",
    without raising -- what Python 3.12 does for a FIN or, over TLS, an RST
    after a Content-Length was announced.
    """

    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        keep: int | None = None,
    ) -> None:
        super().__init__(body if keep is None else body[:keep])
        self.status = status
        self.headers = {"Content-Length": str(len(body)), **(headers or {})}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False


class _FakeModelScope:
    """Several ModelScope hosts, each holding some repositories.

    `listed` overrides what the API reports for a file (size, SHA-256): a host
    can report the pinned hash while serving other bytes, which is exactly
    the case local hashing exists for.
    """

    def __init__(self) -> None:
        self._repos: dict[tuple[str, str], dict[str, bytes]] = {}
        self._listed: dict[tuple[str, str], dict[str, tuple[int, str | None]]] = {}
        self._served: dict[tuple[str, str], dict[str, bytes]] = {}
        self._failing: dict[str, BaseException] = {}
        self._file_failing: dict[tuple[str, str], BaseException] = {}
        self._cuts: dict[tuple[str, str], int] = {}
        self._misranges: dict[tuple[str, str], str] = {}
        self.requests: list[str] = []
        self.ranges: dict[str, str] = {}
        self.fetches: list[tuple[str, str, str]] = []  # host, file, Range

    def fail(self, endpoint: str, error: BaseException) -> None:
        """Every request to `endpoint` raises `error` (unreachable, 429...)."""
        self._failing[endpoint] = error

    def fail_file(self, endpoint: str, name: str, error: BaseException) -> None:
        """Downloads of `name` from `endpoint` raise `error`; its listing works
        (a proxy that allows the API and blocks the weights' CDN)."""
        self._file_failing[(endpoint, name)] = error

    def cut(self, endpoint: str, name: str, keep: int) -> None:
        """Every download of `name` from `endpoint` closes after `keep` bytes
        of the answer, after announcing all of them."""
        self._cuts[(endpoint, name)] = keep

    def misrange(self, endpoint: str, name: str, how: str) -> None:
        """Every resume of `name` from `endpoint` is answered wrongly: "from 0"
        (a 206 with the whole file), "total *" (the same with an unknown
        total), "unreadable" (a 206 without Content-Range), "short" (a 206
        from the byte asked for that stops one byte before the end) or
        "416"."""
        self._misranges[(endpoint, name)] = how

    def heal(self) -> None:
        self._file_failing.clear()
        self._cuts.clear()
        self._misranges.clear()

    def asked_hosts(self) -> set[str]:
        return {urllib.parse.urlsplit(url).netloc for url in self.requests}

    def host(
        self,
        endpoint: str,
        repo_id: str,
        files: dict[str, bytes],
        *,
        listed: dict[str, tuple[int, str | None]] | None = None,
        served: dict[str, bytes] | None = None,
    ) -> None:
        """`served` replaces what a download of a file returns, while the
        listing still describes `files`."""
        self._repos[(endpoint, repo_id)] = dict(files)
        self._listed[(endpoint, repo_id)] = dict(listed or {})
        self._served[(endpoint, repo_id)] = dict(served or {})

    def downloads(self) -> list[str]:
        return [url for url in self.requests if "/resolve/" in url]

    def open(self, url: str, headers=None, timeout=60):
        self.requests.append(url)
        if headers and "Range" in headers:
            self.ranges[url] = headers["Range"]
        parts = urllib.parse.urlsplit(url)
        endpoint = f"{parts.scheme}://{parts.netloc}"
        path = urllib.parse.unquote(parts.path)
        if endpoint in self._failing:
            raise self._failing[endpoint]
        if path.startswith("/api/v1/models/"):
            rest = path[len("/api/v1/models/") :]
            for suffix in ("/revisions", "/repo/files"):
                if rest.endswith(suffix):
                    repo_id = rest[: -len(suffix)]
                    break
            else:
                raise AssertionError(f"unexpected API call {url}")
            files = self._repos.get((endpoint, repo_id))
            if files is None:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if suffix == "/revisions":
                return _Response(json.dumps({"Success": True}).encode())
            listed = self._listed[(endpoint, repo_id)]
            entries = [
                {
                    "Type": "blob",
                    "Path": name,
                    "Size": listed.get(name, (len(data), _sha256(data)))[0],
                    "Sha256": listed.get(name, (len(data), _sha256(data)))[1],
                }
                for name, data in files.items()
            ]
            payload = {"Success": True, "Data": {"Files": entries}}
            return _Response(json.dumps(payload).encode())
        if path.startswith("/models/") and "/resolve/" in path:
            repo_id, _, tail = path[len("/models/") :].partition("/resolve/")
            _revision, _, name = tail.partition("/")
            files = self._repos.get((endpoint, repo_id))
            if files is None or name not in files:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            rng = (headers or {}).get("Range", "")
            self.fetches.append((parts.netloc, name, rng))
            if (endpoint, name) in self._file_failing:
                raise self._file_failing[(endpoint, name)]
            body = self._served[(endpoint, repo_id)].get(name, files[name])
            keep = self._cuts.get((endpoint, name))
            start = int(rng.split("=")[1].split("-")[0]) if rng else 0
            how = self._misranges.get((endpoint, name))
            if start and how is not None:
                if how == "416":
                    raise urllib.error.HTTPError(
                        url, 416, "Range Not Satisfiable", {}, None
                    )
                if how == "short":
                    end = len(body) - 2
                    return _Response(
                        body[start:-1],
                        status=206,
                        headers={"Content-Range": f"bytes {start}-{end}/{len(body)}"},
                    )
                ranges = {
                    "from 0": f"bytes 0-{len(body) - 1}/{len(body)}",
                    "total *": f"bytes 0-{len(body) - 1}/*",
                    "unreadable": "",
                }
                headers = {"Content-Range": ranges[how]} if ranges[how] else {}
                return _Response(body, status=206, headers=headers)
            if start:
                return _Response(
                    body[start:],
                    status=206,
                    headers={
                        "Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}"
                    },
                    keep=keep,
                )
            return _Response(body, keep=keep)
        raise AssertionError(f"unexpected request {url}")


@pytest.fixture(autouse=True)
def _mirror_on(monkeypatch):
    """The suite turns the fallback off (`conftest.py`); this file tests it."""
    monkeypatch.delenv("STT_APP_DISABLE_MODELSCOPE", raising=False)
    monkeypatch.delenv("STT_APP_MODELSCOPE_ENDPOINT", raising=False)


@pytest.fixture
def hosts(monkeypatch) -> _FakeModelScope:
    fake = _FakeModelScope()
    monkeypatch.setattr(ms, "_open", fake.open)
    return fake


def _hub_folder_as_it_is(repo_id: str, kwargs: dict) -> str | None:
    """What huggingface_hub 2.6.0 returns when it cannot reach the Hub and no
    cached file listing says the folder is incomplete: a non-empty
    `local_dir` as it is, or the snapshot `refs/<revision>` names in the hub
    cache (`_snapshot_download.py`, the `tree_entries is None` branch).
    1.33.0 took that branch for a pinned commit only offline."""
    local_dir = kwargs.get("local_dir")
    if local_dir is not None:
        folder = Path(local_dir)
        return str(folder) if folder.is_dir() and any(folder.iterdir()) else None
    if kwargs.get("cache_dir") is None:
        return None  # the user's real cache: never read by a test
    root = Path(str(kwargs["cache_dir"])) / f"models--{repo_id.replace('/', '--')}"
    ref = root / "refs" / str(kwargs.get("revision") or "main")
    if not ref.is_file():
        return None
    snapshot = root / "snapshots" / ref.read_text(encoding="utf-8").strip()
    return str(snapshot) if snapshot.is_dir() else None


@pytest.fixture(params=["raises", "returns the folder"])
def blocked_hub(request, monkeypatch) -> str:
    """Hugging Face cannot be reached, in both forms the app meets: the hub
    raises, or (2.6.0, from a folder that already holds something) it
    returns that folder as it is. A test that passes against only the first
    form hid the second for a whole release."""

    def blocked(repo_id, **kwargs):
        if request.param == "returns the folder":
            found = _hub_folder_as_it_is(repo_id, kwargs)
            if found is not None:
                return found
        raise OSError("huggingface.co blocked by the proxy")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", blocked)
    return request.param


# For a test whose folder starts as a complete install the mirror must
# replace: a hub that returns the folder keeps such an install as it is
# (`test_an_old_complete_install_stays_usable_after_the_pinned_table_changed`).
_HUB_RAISES = pytest.mark.parametrize("blocked_hub", ["raises"], indirect=True)


@pytest.fixture
def fluid(monkeypatch, tmp_path) -> Path:
    """Fluid Speech Pro pinned to `_FILES`; returns its download folder."""
    monkeypatch.setitem(
        config.PINNED_MODEL_FILES, FLUID_SPEECH_PRO_MODEL_SIZE, _pinned(_FILES)
    )
    destination = tmp_path / "fluid-speech-pro-onnx"
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: destination,
    )
    return destination


def _installed(destination: Path) -> dict[str, bytes]:
    if not destination.is_dir():
        return {}
    return {
        path.relative_to(destination).as_posix(): path.read_bytes()
        for path in destination.rglob("*")
        if path.is_file()
    }


def _readable(message: str) -> str:
    """What every error text here must be: no double full stop, and a sentence
    that says a partial was deleted or that what arrived is kept names the
    file it is about, so the two never seem to contradict each other."""
    assert ".." not in message, message
    for sentence in re.split(r"(?<=\.)\s+(?=[A-Z])", message):
        if "partial was deleted" in sentence or "arrived" in sentence:
            assert re.search(r"'[^']+'", sentence), sentence
    return message


def test_a_pinned_model_installs_from_a_copy_whose_every_file_matches(
    hosts, blocked_hub, fluid, caplog
):
    """modelscope.cn has no copy; the owner's modelscope.ai copy matches."""
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    with caplog.at_level(logging.INFO):
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    asked = [urllib.parse.urlsplit(url).netloc for url in hosts.requests]
    assert asked.index("www.modelscope.cn") < asked.index("www.modelscope.ai")
    assert "modelscope.ai" in caplog.text
    assert FLUID_AI_REPO in caplog.text


def test_one_altered_byte_fails_naming_the_file_and_installs_nothing(
    hosts, blocked_hub, fluid
):
    """The host reports the pinned hash and serves other bytes. Only the hash
    computed over the bytes on disk can tell, and no file of the model may
    reach its final name -- not even the ones that did match, or the model
    would look installed with one file from somewhere else."""
    weights = "encoder-model.int8.onnx.data"
    altered = bytearray(_FILES[weights])
    altered[100] ^= 0x01
    pinned = _pinned(_FILES).files[weights]
    hosts.host(
        AI,
        FLUID_AI_REPO,
        {**_FILES, weights: bytes(altered)},
        listed={weights: (pinned.size, pinned.sha256)},
    )

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    assert weights in message
    assert "SHA-256" in message
    installed = _installed(fluid)
    assert not set(installed) & set(_FILES), installed
    assert not [name for name in installed if name.startswith(weights)]


def test_an_extra_file_on_the_mirror_is_never_downloaded(hosts, blocked_hub, fluid):
    """A copy may carry more than the commit's files (an fp32 graph, its own
    README). Only the table's files are fetched, by exact name."""
    hosts.host(
        AI,
        FLUID_AI_REPO,
        {**_FILES, "README.md": b"mirror readme", "encoder-model.int8.onnx.x": b"x"},
    )

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert not [url for url in hosts.downloads() if url.endswith(("README.md", ".x"))]


def test_a_copy_missing_one_file_is_passed_over_for_the_next_host(
    hosts, blocked_hub, fluid
):
    """modelscope.cn holds the upstream name without `vocab.txt`: a normal
    miss, decided from the listing before a byte is fetched there."""
    hosts.host(
        CN, FLUID_HUB_REPO, {k: v for k, v in _FILES.items() if k != "vocab.txt"}
    )
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert hosts.downloads()
    assert not [url for url in hosts.downloads() if url.startswith(CN)]


def test_a_failed_listing_still_tries_the_next_repository_on_the_same_host(
    hosts, blocked_hub, fluid, monkeypatch
):
    hosts.host(CN, FLUID_AI_REPO, _FILES)
    contacted = []

    def open_copy(url, **kwargs):
        contacted.append(url)
        if f"/{FLUID_HUB_REPO}/repo/files" in url:
            raise urllib.error.URLError("one listing failed")
        return hosts.open(url, **kwargs)

    monkeypatch.setattr(ms, "_open", open_copy)

    assert local_webgpu_asr.download_webgpu_model_snapshot(
        FLUID_SPEECH_PRO_MODEL_SIZE
    ) == str(fluid)
    assert _installed(fluid) == _FILES
    assert contacted and all(url.startswith(CN) for url in contacted)


def test_without_a_matching_copy_nothing_is_fetched_and_the_error_says_so(
    hosts, blocked_hub, fluid
):
    hosts.host(
        CN, FLUID_HUB_REPO, {k: v for k, v in _FILES.items() if k != "vocab.txt"}
    )

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert hosts.downloads() == []
    assert _installed(fluid) == {}
    message = _readable(str(excinfo.value))
    assert "modelscope.cn" in message and "modelscope.ai" in message
    assert "internet connection" not in message
    # Nothing was fetched, so nothing waits to be resumed.
    assert "resumes" not in message, message


def test_the_mirror_hook_hears_which_host_serves_the_download(
    hosts, blocked_hub, fluid
):
    """What the download worker forwards to the status line."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    heard: list[str] = []

    local_faster_whisper.download_model_snapshot(
        FLUID_SPEECH_PRO_MODEL_SIZE, mirror_hook=heard.append
    )

    assert heard == ["modelscope.cn"]


def test_an_explicit_endpoint_is_the_only_host_asked(
    hosts, blocked_hub, fluid, monkeypatch
):
    mirror = "https://mirror.example"
    monkeypatch.setenv("STT_APP_MODELSCOPE_ENDPOINT", mirror)
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    hosts.host(mirror, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert {urllib.parse.urlsplit(url).netloc for url in hosts.requests} == {
        "mirror.example"
    }


# --------------------------------------------------------------------------
_WHISPER_FILES = {
    "config.json": b"{}",
    "model.bin": b"weights",
    "tokenizer.json": b"{}",
    "vocabulary.json": b"[]",
    "preprocessor_config.json": b"{}",
}

_NEW_PINS = (
    "large-v3",
    "large-v3-turbo",
    "cohere-transcribe-03-2026",
    NEMOTRON_MODEL_SIZE,
)


@pytest.mark.parametrize("model_name", _NEW_PINS)
def test_every_new_pin_is_registered(model_name):
    pinned = config.PINNED_MODEL_FILES[model_name]
    assert re.fullmatch(r"[a-f0-9]{40}", pinned.revision)
    assert pinned.files and all(
        entry.size > 0 and re.fullmatch(r"[a-f0-9]{64}", entry.sha256)
        for entry in pinned.files.values()
    )


@pytest.mark.parametrize("model_name", _NEW_PINS)
def test_complete_legacy_folder_remains_usable_with_a_different_pin(
    tmp_path, model_name
):
    if model_name in config.FASTER_WHISPER_MODEL_SIZES:
        root = local_faster_whisper.download_destination_dir(model_name, str(tmp_path))
        files = _WHISPER_FILES
        resolve = local_faster_whisper.resolve_cached_whisper_snapshot
        folder = root / "snapshots" / "old"
    else:
        folder = local_webgpu_asr.webgpu_download_destination(model_name, str(tmp_path))
        files = dict.fromkeys(
            local_webgpu_asr._MODEL_LAYOUTS[model_name].required_files, b"x"
        )
        resolve = local_webgpu_asr.resolve_cached_webgpu_model_path
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    assert resolve(model_name, str(tmp_path)) == folder


@pytest.mark.parametrize("model_name", _NEW_PINS)
def test_new_pin_rejects_bad_bytes_and_tries_each_source(
    hosts, monkeypatch, tmp_path, model_name
):
    files = (
        _WHISPER_FILES
        if model_name in config.FASTER_WHISPER_MODEL_SIZES
        else {
            name: f"{name} bytes".encode()
            for name in local_webgpu_asr._MODEL_LAYOUTS[model_name].required_files
        }
    )
    weight = max(files, key=lambda name: len(files[name]))
    bad = {**files, weight: bytes([files[weight][0] ^ 1]) + files[weight][1:]}
    monkeypatch.setitem(config.PINNED_MODEL_FILES, model_name, _pinned(files))
    repo = config.MODEL_REPO_MAP[model_name]
    alternate = "owner/alternate"
    monkeypatch.setitem(config.MODELSCOPE_EXTRA_REPOS, model_name, (alternate,))
    root = local_faster_whisper.download_destination_dir(model_name, str(tmp_path))
    assert root is not None
    final = (
        root / "snapshots" / f"stt-{_REVISION}"
        if model_name in config.FASTER_WHISPER_MODEL_SIZES
        else root
    )

    def hub(repo_id, **kwargs):
        assert repo_id == repo
        assert kwargs["revision"] == _REVISION
        assert set(kwargs["allow_patterns"]) == set(files)
        folder = Path(kwargs["local_dir"])
        for name, data in bad.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return str(folder)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", hub)
    hosts.host(CN, repo, files, served={weight: bad[weight]})
    hosts.host(AI, alternate, files)

    path = local_faster_whisper.download_model_snapshot(model_name, str(tmp_path))

    assert Path(path) == final
    assert {name: (final / name).read_bytes() for name in files} == files
    assert [
        (urllib.parse.urlsplit(url).netloc, url.split("/models/")[1].split("/repo/")[0])
        for url in hosts.requests
        if "/repo/files" in url
    ] == [
        ("www.modelscope.cn", repo),
        ("www.modelscope.cn", alternate),
        ("www.modelscope.ai", repo),
        ("www.modelscope.ai", alternate),
    ]

    # Run again with a fresh cache, every source failing. Wrong bytes must
    # never be visible at a final name in either cache layout.
    hosts._repos.pop((AI, alternate))
    second = tmp_path / "second"
    with pytest.raises(RuntimeError) as failure:
        local_faster_whisper.download_model_snapshot(model_name, str(second))
    message = str(failure.value)
    assert "Hugging Face" in message and "SHA-256" in message and weight in message
    assert message.count("modelscope.cn") >= 2 and message.count("modelscope.ai") >= 2
    assert repo in message and alternate in message
    assert not list(second.rglob(Path(weight).name))
    assert model_name not in local_faster_whisper.find_cached_models(str(second))


# Pinned models: a host that fails is a miss, and so is a copy that fails.

_WEIGHTS = "encoder-model.int8.onnx.data"


def _altered(data: bytes) -> bytes:
    changed = bytearray(data)
    changed[5] ^= 0x01
    return bytes(changed)


def test_a_copy_that_fails_the_hash_makes_way_for_the_next(hosts, blocked_hub, fluid):
    """modelscope.cn lists the pinned hashes and serves other weights; the
    owner's modelscope.ai copy is good. The first failure must not end the
    download. The file that failed its hash is fetched again from the next
    copy; the files that matched are the commit's bytes whichever copy sent
    them, so they are kept and checked again, not fetched again."""
    hosts.host(
        CN, FLUID_HUB_REPO, _FILES, served={_WEIGHTS: _altered(_FILES[_WEIGHTS])}
    )
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    from_ai = {url.rsplit("/", 1)[1] for url in hosts.downloads() if url.startswith(AI)}
    assert from_ai == {_WEIGHTS}


def test_when_every_copy_fails_the_error_names_each_one(hosts, blocked_hub, fluid):
    bad = {_WEIGHTS: _altered(_FILES[_WEIGHTS])}
    hosts.host(CN, FLUID_HUB_REPO, _FILES, served=bad)
    hosts.host(AI, FLUID_AI_REPO, _FILES, served=bad)

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    for host, repo_id in (
        ("modelscope.cn", FLUID_HUB_REPO),
        ("modelscope.ai", FLUID_AI_REPO),
    ):
        assert f"{host} ({repo_id})" in message, message
    assert message.count(_WEIGHTS) >= 2
    assert not set(_installed(fluid)) & set(_FILES)
    # The weights that failed their hash are gone; what matched stays staged.
    assert f"{_WEIGHTS}.ms-part" not in _installed(fluid)


@pytest.mark.parametrize(
    ("hub_error", "detail", "ssl_hint"),
    [
        (ConnectionError("network disconnected mid-transfer"), "disconnected", False),
        (TimeoutError(), "TimeoutError", False),
        (
            ssl.SSLCertVerificationError(
                "The root was not trusted by the trust provider"
            ),
            "not trusted by the trust provider",
            True,
        ),
    ],
)
def test_hub_failure_after_a_wrong_file_keeps_both_reasons(
    hosts, fluid, monkeypatch, hub_error, detail, ssl_hint
):
    def snapshot(_repo_id, **kwargs):
        stage = Path(kwargs["local_dir"])
        stage.mkdir(parents=True)
        (stage / _WEIGHTS).write_bytes(_altered(_FILES[_WEIGHTS]))
        raise hub_error

    monkeypatch.setattr(huggingface_hub, "snapshot_download", snapshot)
    with pytest.raises(RuntimeError) as error:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = str(error.value)
    assert detail in message
    assert (config.DOC_SSL_PROXY_PATH in message) is ssl_hint
    assert f"SHA-256 mismatch for {_WEIGHTS}" in message
    assert "modelscope.cn" in message and "modelscope.ai" in message


@pytest.mark.parametrize(
    "error",
    [http.client.IncompleteRead(b'{"Succ'), http.client.BadStatusLine("garbage")],
    ids=["incomplete read", "bad status line"],
)
def test_a_broken_http_answer_is_a_host_that_failed(hosts, blocked_hub, fluid, error):
    hosts.fail(CN, error)
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES


def test_a_copy_listing_another_size_is_passed_over_before_a_byte(
    hosts, blocked_hub, fluid
):
    """The listed size rules a copy out even when the host gives no hash."""
    hosts.host(
        CN,
        FLUID_HUB_REPO,
        _FILES,
        listed={_WEIGHTS: (len(_FILES[_WEIGHTS]) + 1, None)},
    )
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert not [url for url in hosts.downloads() if url.startswith(CN)]


# --------------------------------------------------------------------------
# What the error says: unreachable is not "no copy", and a switched-off or
# refused host was not asked.


def test_unreachable_hosts_are_not_reported_as_holding_no_copy(
    hosts, blocked_hub, fluid
):
    hosts.fail(CN, urllib.error.URLError("proxy refused modelscope.cn"))
    hosts.fail(AI, urllib.error.URLError("proxy refused modelscope.ai"))

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    assert "modelscope.cn could not be reached" in message, message
    assert "modelscope.ai could not be reached" in message, message
    assert "none holds" not in message


def test_an_unusable_listing_is_not_reported_as_a_missing_copy(
    hosts, blocked_hub, fluid
):
    hosts.host(CN, FLUID_HUB_REPO, _FILES, listed={"config.json": (-1, None)})

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    assert f"modelscope.cn ({FLUID_HUB_REPO}) failed" in message, message
    assert "negative size" in message, message
    assert f"modelscope.cn ({FLUID_HUB_REPO}) does not exist" not in message


def test_a_refused_override_endpoint_is_not_reported_as_asked(
    hosts, blocked_hub, fluid, monkeypatch
):
    monkeypatch.setenv("STT_APP_MODELSCOPE_ENDPOINT", "http://mirror.corp.example")

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    assert hosts.requests == []
    assert "was asked" not in message and "were asked" not in message, message
    assert "STT_APP_MODELSCOPE_ENDPOINT" in message and "HTTPS" in message, message


@pytest.mark.parametrize(
    "model_name", [FLUID_SPEECH_PRO_MODEL_SIZE, config.GRANITE_CTC_MODEL_SIZE]
)
def test_a_switched_off_fallback_is_named_not_blamed_on_the_hosts(
    hosts, blocked_hub, fluid, monkeypatch, model_name
):
    monkeypatch.setenv("STT_APP_DISABLE_MODELSCOPE", "1")

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(model_name)

    message = _readable(str(excinfo.value))
    assert hosts.requests == []
    assert "STT_APP_DISABLE_MODELSCOPE" in message, message
    assert "holds" not in message, message


# --------------------------------------------------------------------------
# A failed transfer never becomes the prefix of the next one.


def test_a_short_answer_is_discarded_not_resumed(hosts, blocked_hub, fluid):
    """A proxy's 200 error page in place of the weights: the next attempt
    must start from zero, not append the real bytes to the page."""
    page = b"<html><body>502 Bad Gateway</body></html>"
    hosts.host(AI, FLUID_AI_REPO, _FILES, served={_WEIGHTS: page})

    with pytest.raises(RuntimeError):
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert f"{_WEIGHTS}.ms-part" not in _installed(fluid)
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    hosts.ranges.clear()

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert hosts.ranges == {}


def test_a_stale_partial_with_other_bytes_is_fetched_again_at_once(
    hosts, blocked_hub, fluid
):
    """A full-size `.ms-part` left by an earlier run holds other bytes: the
    hash rejects it, and the same attempt fetches the file afresh instead of
    failing the whole download."""
    fluid.mkdir(parents=True)
    (fluid / f"{_WEIGHTS}.ms-part").write_bytes(_altered(_FILES[_WEIGHTS]))
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES


def test_a_transfer_that_ended_short_leaves_no_partial(monkeypatch, tmp_path):
    """The answer ended cleanly with the wrong length (a proxy's error page):
    that is a wrong file, not an interrupted one, so nothing may be resumed
    from it -- for an unpinned file without a hash, the glued result would
    otherwise be installed unchecked."""
    data = b"0123456789" * 10
    monkeypatch.setattr(
        ms, "_open", lambda *_a, **_k: _Response(b"<html>502 Bad Gateway</html>")
    )
    dest = tmp_path / "f.bin"

    with pytest.raises(ms.ModelScopeError):
        ms._download_file(
            "o/r",
            "master",
            "f.bin",
            dest,
            len(data),
            sha256=_sha256(data),
        )

    assert not (tmp_path / "f.bin.ms-part").exists()


def test_an_interrupted_transfer_is_resumed(monkeypatch, tmp_path):
    """Resume stays for what was merely cut off: the answer announced 100
    bytes and the connection closed after 40, which `http.client` reports as
    a short read, not an exception."""
    data = b"0123456789" * 10
    calls: list[dict] = []

    def fake_open(url, headers=None, timeout=60):
        calls.append(dict(headers or {}))
        if len(calls) == 1:
            return _Response(data, keep=40)
        return _Response(
            data[40:],
            status=206,
            headers={"Content-Range": f"bytes 40-{len(data) - 1}/{len(data)}"},
        )

    monkeypatch.setattr(ms, "_open", fake_open)
    dest = tmp_path / "f.bin"
    sha = _sha256(data)

    with pytest.raises(ms.TransferInterrupted):
        ms._download_file("o/r", "master", "f.bin", dest, len(data), sha256=sha)
    assert (tmp_path / "f.bin.ms-part").stat().st_size == 40

    ms._download_file("o/r", "master", "f.bin", dest, len(data), sha256=sha)

    assert dest.with_name(dest.name + ms._PARTIAL_SUFFIX).read_bytes() == data
    assert calls[1] == {"Range": "bytes=40-"}


def test_a_file_of_size_0_stages_an_empty_file(monkeypatch, tmp_path):
    """Nothing is left to fetch for an empty file, and nothing was written
    either: the verification found no partial and raised
    `FileNotFoundError`, which is no `ModelScopeError`."""
    requests: list[str] = []
    monkeypatch.setattr(
        ms, "_open", lambda url, *_a, **_k: requests.append(url) or _Response(b"")
    )
    dest = tmp_path / "empty.txt"

    staged = ms._download_file(
        "o/r", "master", "empty.txt", dest, 0, sha256=_sha256(b"")
    )

    written = tmp_path / ("empty.txt.ms-part" if staged else "empty.txt")
    assert staged
    assert written.read_bytes() == b""


def test_a_pinned_model_with_an_empty_file_installs(
    hosts, blocked_hub, fluid, monkeypatch
):
    files = {**_FILES, "NOTICE": b""}
    monkeypatch.setitem(
        config.PINNED_MODEL_FILES, FLUID_SPEECH_PRO_MODEL_SIZE, _pinned(files)
    )
    hosts.host(AI, FLUID_AI_REPO, files)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == files


def test_a_file_that_cannot_be_read_back_is_a_modelscope_error(monkeypatch, tmp_path):
    """The bytes arrived, and reading them back for the hash fails (a scanner
    holds the file): a `ModelScopeError`, so the search goes on to the next
    copy instead of ending with a bare `OSError`."""
    data = b"0123456789" * 10
    monkeypatch.setattr(ms, "_open", lambda *_a, **_k: _Response(data))

    def unreadable(_path):
        raise PermissionError(13, "The file is in use")

    monkeypatch.setattr(ms, "_file_sha256", unreadable)

    with pytest.raises(ms.ModelScopeError, match=r"'f\.bin'"):
        ms._download_file(
            "o/r",
            "master",
            "f.bin",
            tmp_path / "f.bin",
            len(data),
            sha256=_sha256(data),
        )


class _ResetMidBody(_Response):
    """A 200 that sends `keep` bytes and then fails with a connection reset;
    `length` says whether it announced a Content-Length (chunked if not)."""

    def __init__(self, body: bytes, keep: int, *, length: bool) -> None:
        super().__init__(body, keep=keep)
        if not length:
            del self.headers["Content-Length"]

    def read(self, amt=-1):
        chunk = super().read(amt)
        if not chunk:
            raise ConnectionResetError(10054, "connection reset by peer")
        return chunk

    def read1(self, amt=-1):
        return self.read(amt)


@pytest.mark.parametrize("length", [False, True])
def test_a_reset_mid_file_keeps_the_partial(monkeypatch, tmp_path, length):
    data = b"0123456789" * 10
    monkeypatch.setattr(
        ms, "_open", lambda *_a, **_k: _ResetMidBody(data, 40, length=length)
    )
    with pytest.raises(ms.TransferInterrupted):
        ms._download_file(
            "o/r",
            "master",
            "f.bin",
            tmp_path / "f.bin",
            len(data),
            sha256=_sha256(data),
        )
    assert (tmp_path / "f.bin.ms-part").read_bytes() == data[:40]


class _CuttingServer:
    """A real local HTTP server (plain TCP, no TLS) that announces a file's
    full length and closes the connection after `keep` bytes on its first
    answer, then answers Range requests properly. What reaches
    `_fetch_and_finish` is the real `http.client.HTTPResponse`."""

    def __init__(self, data: bytes, keep: int) -> None:
        import http.server
        import threading

        self.data, self.keep, self.ranges = data, keep, []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_GET(self):
                rng = self.headers.get("Range", "")
                outer.ranges.append(rng)
                start = int(rng.split("=")[1].split("-")[0]) if rng else 0
                body = outer.data[start:]
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(body)))
                if start:
                    last = len(outer.data) - 1
                    self.send_header(
                        "Content-Range", f"bytes {start}-{last}/{len(outer.data)}"
                    )
                self.end_headers()
                if len(outer.ranges) == 1:
                    self.wfile.write(body[: outer.keep])
                    self.wfile.flush()
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/f.bin"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def open(self, _url, headers=None, timeout=60):
        request = urllib.request.Request(self.url, headers=headers or {})
        return urllib.request.urlopen(request, timeout=timeout)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_a_connection_closed_mid_file_over_a_real_socket_is_resumed(
    monkeypatch, tmp_path
):
    data = bytes(range(256)) * 400  # 102,400 bytes
    server = _CuttingServer(data, keep=30_000)
    monkeypatch.setattr(ms, "_open", server.open)
    dest = tmp_path / "f.bin"
    try:
        with pytest.raises(ms.TransferInterrupted):
            ms._download_file(
                "o/r", "master", "f.bin", dest, len(data), sha256=_sha256(data)
            )
        assert (tmp_path / "f.bin.ms-part").stat().st_size == 30_000

        ms._download_file(
            "o/r", "master", "f.bin", dest, len(data), sha256=_sha256(data)
        )
    finally:
        server.close()

    assert dest.with_name(dest.name + ms._PARTIAL_SUFFIX).read_bytes() == data
    assert server.ranges == ["", "bytes=30000-"]


class _DrippingServer:
    """A real local HTTP server that announces the whole file and then sends one
    byte per `interval` seconds: every wait is short, so no socket timeout trips,
    yet the file never finishes within any sensible time."""

    def __init__(self, data: bytes, interval: float) -> None:
        import http.server
        import threading

        outer = self
        self.data, self.interval, self.ranges = data, interval, []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_GET(self):
                outer.ranges.append(self.headers.get("Range", ""))
                self.send_response(200)
                self.send_header("Content-Length", str(len(outer.data)))
                self.end_headers()
                try:
                    for index in range(len(outer.data)):
                        self.wfile.write(outer.data[index : index + 1])
                        self.wfile.flush()
                        time.sleep(outer.interval)
                except OSError:
                    pass  # the client gave up

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/f.bin"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def open(self, _url, headers=None, timeout=60):
        request = urllib.request.Request(self.url, headers=headers or {})
        return urllib.request.urlopen(request, timeout=timeout)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_a_host_that_drips_bytes_ends_as_an_interrupted_transfer_with_its_partial(
    monkeypatch, tmp_path
):
    """Each byte arrives well within the socket timeout, so only a deadline
    per file ends the transfer; what arrived is kept for the next run."""
    data = b"0123456789ab"
    monkeypatch.setattr(ms, "_FILE_DEADLINE_BASE_S", 0.6)
    monkeypatch.setattr(ms, "_MIN_RATE_BYTES_PER_S", 1_000_000)
    server = _DrippingServer(data, interval=0.25)  # 3 s for the file
    monkeypatch.setattr(ms, "_open", server.open)
    began = time.monotonic()
    try:
        with pytest.raises(ms.TransferInterrupted, match="too slow") as caught:
            ms._download_file(
                "o/r",
                "master",
                "f.bin",
                tmp_path / "f.bin",
                len(data),
                sha256=_sha256(data),
            )
    finally:
        server.close()
    elapsed = time.monotonic() - began

    assert elapsed < 2.0, elapsed
    kept = (tmp_path / "f.bin.ms-part").read_bytes()
    assert kept and data.startswith(kept) and len(kept) < len(data)
    assert f"{len(kept)} of {len(data)} bytes" in str(caught.value)


def test_a_slow_host_inside_the_deadline_still_finishes_the_file(monkeypatch, tmp_path):
    data = b"0123456789ab"
    monkeypatch.setattr(ms, "_FILE_DEADLINE_BASE_S", 5.0)
    server = _DrippingServer(data, interval=0.05)
    monkeypatch.setattr(ms, "_open", server.open)
    try:
        ms._download_file(
            "o/r",
            "master",
            "f.bin",
            tmp_path / "f.bin",
            len(data),
            sha256=_sha256(data),
        )
    finally:
        server.close()

    assert (tmp_path / "f.bin.ms-part").read_bytes() == data


def test_a_host_that_ignores_range_gets_the_whole_files_time(monkeypatch, tmp_path):
    """All but one byte is on disk, so the time budget is the one for a single
    byte; the host answers the Range request with the whole file (HTTP 200),
    which then has to arrive inside the whole file's budget. It was cut off
    as "too slow" after the single byte's time, on every later run again."""
    data = b"0123456789ab"
    (tmp_path / "f.bin.ms-part").write_bytes(data[:-1])
    monkeypatch.setattr(ms, "_FILE_DEADLINE_BASE_S", 0.0)
    monkeypatch.setattr(ms, "_MIN_RATE_BYTES_PER_S", 5)  # 0.2 s a byte, 2.4 s a file
    server = _DrippingServer(data, interval=0.05)  # 0.6 s for the file
    monkeypatch.setattr(ms, "_open", server.open)
    try:
        ms._download_file(
            "o/r",
            "master",
            "f.bin",
            tmp_path / "f.bin",
            len(data),
            sha256=_sha256(data),
        )
    finally:
        server.close()

    assert server.ranges == [f"bytes={len(data) - 1}-"]
    assert (tmp_path / "f.bin.ms-part").read_bytes() == data


# --------------------------------------------------------------------------
# A transfer that fails on one copy of a pinned model moves on to the next,
# keeping what arrived: every copy must hold the commit's bytes, so a prefix
# from one is a prefix of the other, and the final SHA-256 decides.


def test_a_connection_cut_mid_file_keeps_the_partial_for_the_next_run(
    hosts, blocked_hub, fluid
):
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    hosts.cut(AI, _WEIGHTS, 40)

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert (fluid / f"{_WEIGHTS}.ms-part").stat().st_size == 40
    message = _readable(str(excinfo.value))
    assert "resumes it where it stopped" in message, message
    assert f"'{_WEIGHTS}'" in message.split("What arrived")[1], message
    hosts.heal()
    hosts.fetches.clear()

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert ("www.modelscope.ai", _WEIGHTS, "bytes=40-") in hosts.fetches


_FILE_FAILURES = {
    "403": urllib.error.HTTPError(CN, 403, "Forbidden", {}, None),
    "429": urllib.error.HTTPError(CN, 429, "Too Many Requests", {}, None),
    "cdn blocked": urllib.error.URLError("proxy refused cdn-lfs-cn-1.modelscope.cn"),
    "bad status line": http.client.BadStatusLine("garbage"),
}


@pytest.mark.parametrize("failure", sorted(_FILE_FAILURES))
def test_a_copy_whose_download_fails_makes_way_for_the_next(
    hosts, blocked_hub, fluid, failure
):
    """modelscope.cn lists a matching copy, but its weights cannot be fetched
    (a proxy that allows www and blocks the CDN the weights redirect to). The
    good copy on modelscope.ai must be asked in the same run."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    hosts.fail_file(CN, _WEIGHTS, _FILE_FAILURES[failure])

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES


def test_what_a_cut_copy_delivered_is_resumed_from_the_next_copy(
    hosts, blocked_hub, fluid
):
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    hosts.cut(CN, _WEIGHTS, 40)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    weights = [(host, rng) for host, name, rng in hosts.fetches if name == _WEIGHTS]
    assert weights == [("www.modelscope.cn", ""), ("www.modelscope.ai", "bytes=40-")]


def test_a_cut_from_a_lying_copy_is_caught_by_the_hash_and_fetched_afresh(
    hosts, blocked_hub, fluid
):
    """The first copy sends other bytes and is cut off: its prefix is resumed
    from the next copy, the finished file fails its hash, and the same attempt
    fetches it once more from byte 0. Nothing wrong is installed."""
    pinned = _pinned(_FILES).files[_WEIGHTS]
    hosts.host(
        CN,
        FLUID_HUB_REPO,
        _FILES,
        listed={_WEIGHTS: (pinned.size, pinned.sha256)},
        served={_WEIGHTS: _altered(_FILES[_WEIGHTS])},
    )
    hosts.cut(CN, _WEIGHTS, 40)
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    weights = [(host, rng) for host, name, rng in hosts.fetches if name == _WEIGHTS]
    assert weights == [
        ("www.modelscope.cn", ""),
        ("www.modelscope.ai", "bytes=40-"),
        ("www.modelscope.ai", ""),
    ]


def test_one_file_is_fetched_at_most_twice_per_copy_in_one_attempt(
    hosts, blocked_hub, fluid
):
    """The bound on the work. Four copies (two names on two hosts) all serve
    other weights without a listed hash, and a stale partial waits: each copy
    gets at most one resumed and one whole fetch of the file, here 1 + 4 = 5
    requests (`modelscope_mirror.MAX_FETCHES_PER_COPY`). Nothing loops."""
    bad = {_WEIGHTS: _altered(_FILES[_WEIGHTS])}
    unhashed = {_WEIGHTS: (len(_FILES[_WEIGHTS]), None)}
    for host in (CN, AI):
        for repo in (FLUID_HUB_REPO, FLUID_AI_REPO):
            hosts.host(host, repo, _FILES, listed=unhashed, served=bad)
    fluid.mkdir(parents=True)
    (fluid / f"{_WEIGHTS}.ms-part").write_bytes(bad[_WEIGHTS][:500])

    with pytest.raises(RuntimeError):
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    weights = [rng for _host, name, rng in hosts.fetches if name == _WEIGHTS]
    assert len(weights) == 5, weights
    assert len(weights) <= ms.MAX_FETCHES_PER_COPY * 4
    assert not set(_installed(fluid)) & set(_FILES)


def test_the_fetch_loop_is_bounded_by_max_fetches_per_copy(monkeypatch, tmp_path):
    """The bound is the code's, not only the documentation's: allowed one
    fetch, a resumed file whose hash fails is not fetched a second time."""
    data = b"0123456789" * 10
    calls: list[dict] = []

    def fake_open(url, headers=None, timeout=60):
        calls.append(dict(headers or {}))
        if headers:
            return _Response(
                data[40:], status=206, headers={"Content-Range": "bytes 40-99/100"}
            )
        return _Response(data)

    monkeypatch.setattr(ms, "_open", fake_open)
    monkeypatch.setattr(ms, "MAX_FETCHES_PER_COPY", 1)
    (tmp_path / "f.bin.ms-part").write_bytes(b"X" * 40)  # not a prefix of the file

    with pytest.raises(ms.ChecksumMismatch):
        ms._download_file(
            "o/r", "master", "f.bin", tmp_path / "f.bin", 100, sha256=_sha256(data)
        )

    assert calls == [{"Range": "bytes=40-"}]


@pytest.mark.parametrize("how", ["from 0", "total *", "unreadable", "short", "416"])
def test_a_resume_no_copy_can_serve_is_fetched_again_from_byte_0(
    hosts, blocked_hub, fluid, how
):
    """A good partial of the weights waits, and both hosts answer its resume
    with a 206 for another range, one without a readable range, one that
    stops short of the end although the whole rest was asked for, or a 416.
    Every resume is answered so and the fetch from byte 0 asks no range, so
    the file is fetched exactly twice (`MAX_FETCHES_PER_COPY`), never in a
    loop.
    Neither copy can resume this file, so the first sends it once from byte
    0 and the download finishes in this run; keeping the partial would end
    every later run the same way."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    for endpoint in (CN, AI):
        hosts.misrange(endpoint, _WEIGHTS, how)
    fluid.mkdir(parents=True)
    (fluid / f"{_WEIGHTS}.ms-part").write_bytes(_FILES[_WEIGHTS][:40])

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    weights = [(host, rng) for host, name, rng in hosts.fetches if name == _WEIGHTS]
    assert weights == [("www.modelscope.cn", "bytes=40-"), ("www.modelscope.cn", "")]


def test_a_deleted_and_a_kept_partial_each_name_their_file(hosts, blocked_hub, fluid):
    """modelscope.cn sends a page in place of the weights (a wrong file: its
    partial goes), then modelscope.ai is cut off after 40 bytes (kept). The
    error says both, each about its file, without a double full stop."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES, served={_WEIGHTS: b"<html>502</html>"})
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    hosts.cut(AI, _WEIGHTS, 40)

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    assert "partial was deleted" in message, message
    assert "What arrived of" in message, message


# --------------------------------------------------------------------------
# Texts name only what really happened, and never an override's credentials.


_SECRET_OVERRIDES = {
    "https userinfo": "https://user:s3cret-token@mirror.example",
    "http userinfo": "http://user:s3cret-token@mirror.example",
    "port": "https://mirror.example:s3cret",
    "unsplittable": "https://[s3cret",
    # `urlsplit` accepts these, and `http.client` then raises `InvalidURL`
    # (or `UnicodeEncodeError`) quoting the path, which reached the error
    # text and the log; an empty query or fragment built a wrong URL.
    "space": "https://mirror.example/s3cret token",
    "tab": "https://mirror.example/s3cret\ttoken",
    "crlf": "https://mirror.example/s3cret\r\nX-Header: 1",
    "non-ascii": "https://mirror.example/s3crét",
    "empty query": "https://mirror.example/s3cret?",
    "empty fragment": "https://mirror.example/s3cret#",
    # What `urlsplit` takes for the host of a refused value is part of that
    # value too: a user name before a port that is not a number, a space, a
    # line separator.
    "user as host": "https://s3cret:SEC/RET@mirror.example",
    "space in host": "https://s3cret host.example",
    "line separator in host": "https://s3cret\u2028.example",
}


@pytest.mark.parametrize(
    "model_name", [FLUID_SPEECH_PRO_MODEL_SIZE, NEMOTRON_MODEL_SIZE, "large-v3-turbo"]
)
@pytest.mark.parametrize("override", sorted(_SECRET_OVERRIDES))
def test_an_override_with_credentials_never_shows_them(
    hosts, blocked_hub, fluid, monkeypatch, tmp_path, caplog, model_name, override
):
    """An override with credentials, a port that is not a number, or one that
    cannot be split at all is refused before any request, on every model's
    path, and nothing of its value reaches a text or log, not even what
    `urlsplit` reads as its host."""
    endpoint = _SECRET_OVERRIDES[override]
    monkeypatch.setenv("STT_APP_MODELSCOPE_ENDPOINT", endpoint)
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: tmp_path / "model",
    )

    with caplog.at_level(logging.DEBUG), pytest.raises(RuntimeError) as excinfo:
        local_faster_whisper.download_model_snapshot(model_name, str(tmp_path))

    message = _readable(str(excinfo.value))
    assert hosts.requests == []
    assert "s3cret" not in message, message
    assert "s3cret" not in caplog.text
    assert "not asked" in message, message
    # The sentence names the variable and the rule, nothing of the value.
    assert ms.ENDPOINT_OVERRIDE_ENV in message, message
    assert "mirror.example" not in message, message
    assert "mirror.example" not in caplog.text
    assert "\u2028" not in message and "\u2028" not in caplog.text


def test_turboctc_names_the_host_that_was_asked(
    hosts, blocked_hub, monkeypatch, tmp_path
):
    """With an override, modelscope.cn and modelscope.ai are never contacted,
    so the text may not say that neither holds a copy."""
    monkeypatch.setenv("STT_APP_MODELSCOPE_ENDPOINT", "https://mirror.example")
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: tmp_path / "turboctc",
    )

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(config.GRANITE_CTC_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    assert hosts.asked_hosts() == {"mirror.example"}
    assert "modelscope.cn" not in message and "modelscope.ai" not in message, message
    assert "mirror.example" in message, message


# --------------------------------------------------------------------------
# Publication: a file that cannot be replaced fails cleanly.


def _old_install(destination: Path) -> dict[str, bytes]:
    """An older install of every file at its final name; returns its bytes."""
    destination.mkdir(parents=True, exist_ok=True)
    old = {name: b"old " + data for name, data in _FILES.items()}
    for name, data in old.items():
        (destination / name).write_bytes(data)
    return old


@_HUB_RAISES
def test_a_file_in_use_fails_cleanly_and_the_next_run_needs_no_download(
    hosts, blocked_hub, fluid, monkeypatch
):
    """An older install sits at the final names and its weights are open (on
    Windows, a model loaded by a transcription holds them the same way). The
    run fails naming the file and what to do, changes no installed file, and
    keeps the verified downloads, so the next run only publishes them. The
    old files are set aside before any new one moves: replacing the smaller
    files first would lose their old copies when the weights then fail."""
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    old = _old_install(fluid)
    held = fluid / _WEIGHTS
    real_replace = os.replace

    def refusing(src, dst):
        if held in (Path(src), Path(dst)):
            raise PermissionError(13, "The file is in use", str(src))
        return real_replace(src, dst)

    if os.name != "nt":  # POSIX replaces an open file; Windows refuses it
        monkeypatch.setattr(ms.os, "replace", refusing)

    with held.open("rb"), pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = _readable(str(excinfo.value))
    assert _WEIGHTS in message and "close" in message.lower(), message
    installed = _installed(fluid)
    assert {name: installed.get(name) for name in _FILES} == old
    monkeypatch.setattr(ms.os, "replace", real_replace)
    hosts.fetches.clear()

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert hosts.fetches == []


@_HUB_RAISES
def test_a_failed_move_puts_back_the_files_already_moved_in(
    hosts, blocked_hub, fluid, monkeypatch
):
    """Every old file was set aside, the smaller new files moved in, and then
    the weights could not. The new files go back to their staged names (not
    lost under the returning old ones), so the folder is the old install and
    the next run publishes without fetching."""
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    old = _old_install(fluid)
    real_publish = ms._publish_verified

    def refusing(incomplete, dest, size):
        if dest.name == _WEIGHTS:
            raise PermissionError(13, "The file is in use", str(dest))
        return real_publish(incomplete, dest, size)

    monkeypatch.setattr(ms, "_publish_verified", refusing)

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    _readable(str(excinfo.value))
    installed = _installed(fluid)
    assert {name: installed.get(name) for name in _FILES} == old
    assert {name: installed.get(f"{name}.ms-part") for name in _FILES} == _FILES
    monkeypatch.setattr(ms, "_publish_verified", real_publish)
    hosts.fetches.clear()

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert hosts.fetches == []


def test_a_file_the_folder_lacked_moves_in_after_every_replacement(
    hosts, blocked_hub, fluid, monkeypatch
):
    """An older install lacks `vocab.txt`, the smallest file and so the first
    one staged. The repair after a crash puts set-aside files back, and it
    cannot tell a new file at a name the folder lacked from one that was
    always there. So such a file moves in only once every replacement has:
    a crash before that is undone to exactly the old folder, and a crash
    after it leaves only new files. Moved in first, it stayed beside the
    restored old files (measured with a process killed at each rename)."""
    hosts.host(AI, FLUID_AI_REPO, _FILES)
    _old_install(fluid)
    (fluid / "vocab.txt").unlink()
    moved: list[str] = []
    real_publish = ms._publish_verified

    def recording(incomplete, dest, size):
        moved.append(dest.name)
        return real_publish(incomplete, dest, size)

    monkeypatch.setattr(ms, "_publish_verified", recording)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert sorted(moved) == sorted(_FILES)
    assert moved[-1] == "vocab.txt", moved
    assert _installed(fluid) == _FILES


def test_a_blocked_publication_ends_the_attempt(hosts, blocked_hub, fluid, monkeypatch):
    """A file in use blocks every copy the same way, so the next copy is not
    asked: it would cost a listing and end with the same error."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    def blocked(_staged, _every_target=()):
        raise ms.PublishBlocked("'vocab.txt' could not be replaced; close it.")

    monkeypatch.setattr(ms, "_publish_all", blocked)

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert "'vocab.txt' could not be replaced" in _readable(str(excinfo.value))
    assert hosts.asked_hosts() == {"www.modelscope.cn"}


@_HUB_RAISES
def test_a_publication_killed_midway_is_undone_before_any_request(
    hosts, blocked_hub, fluid
):
    """A crash inside the publication left `vocab.txt` set aside with nothing
    at its name, and `config.json` already replaced by its new file with the
    old copy still set aside. The next download undoes the publication
    before it asks any host: both old files return and the new `config.json`
    goes back to its staged name, so a run in which no host answers leaves
    the old install whole, not old and new files side by side."""
    old = _old_install(fluid)
    os.replace(fluid / "vocab.txt", fluid / f"vocab.txt{ms._SET_ASIDE_SUFFIX}")
    os.replace(fluid / "config.json", fluid / f"config.json{ms._SET_ASIDE_SUFFIX}")
    (fluid / "config.json").write_bytes(_FILES["config.json"])
    hosts.fail(CN, urllib.error.URLError("proxy refused modelscope.cn"))
    hosts.fail(AI, urllib.error.URLError("proxy refused modelscope.ai"))

    with pytest.raises(RuntimeError):
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    installed = _installed(fluid)
    assert {name: installed.get(name) for name in _FILES} == old
    assert installed[f"config.json{ms._PARTIAL_SUFFIX}"] == _FILES["config.json"]
    assert not [name for name in installed if name.endswith(ms._SET_ASIDE_SUFFIX)]


@_HUB_RAISES
def test_a_publication_killed_while_deleting_old_copies_keeps_the_new_install(
    hosts, blocked_hub, fluid
):
    """Every new file had moved in and the crash came while the old copies
    were deleted: the next download deletes the rest and keeps the new
    install."""
    fluid.mkdir(parents=True)
    for name, data in _FILES.items():
        (fluid / name).write_bytes(data)
    (fluid / f"vocab.txt{ms._SET_ASIDE_SUFFIX}").write_bytes(b"old vocab")
    hosts.fail(CN, urllib.error.URLError("proxy refused modelscope.cn"))
    hosts.fail(AI, urllib.error.URLError("proxy refused modelscope.ai"))

    # The complete verified install needs no host.
    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES


def test_a_hugging_face_download_leaves_no_set_aside_file(hosts, fluid, monkeypatch):
    """The repair runs whatever the source: a model that comes from Hugging
    Face after a killed ModelScope publication keeps no `.ms-old` file."""
    fluid.mkdir(parents=True)
    (fluid / f"vocab.txt{ms._SET_ASIDE_SUFFIX}").write_bytes(b"old vocab")

    def from_the_hub(_repo_id, **kwargs):
        stage = Path(kwargs["local_dir"])
        stage.mkdir(parents=True, exist_ok=True)
        for name in kwargs["allow_patterns"]:
            (stage / name).write_bytes(_FILES[name])
        return kwargs["local_dir"]

    monkeypatch.setattr(huggingface_hub, "snapshot_download", from_the_hub)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert hosts.requests == []


def test_hub_download_is_independent_of_a_damaged_legacy_hub_cache(
    hosts, fluid, monkeypatch, tmp_path
):
    legacy_cache = tmp_path / "hub-cache"
    legacy_cache.mkdir()
    damaged = legacy_cache / "weights"
    damaged.write_bytes(_altered(_FILES[_WEIGHTS]))

    def snapshot(_repo_id, **kwargs):
        stage = Path(kwargs["local_dir"])
        stage.mkdir(parents=True)
        copies_legacy = Path(kwargs.get("cache_dir", legacy_cache)) == legacy_cache
        for name in kwargs["allow_patterns"]:
            data = (
                damaged.read_bytes()
                if copies_legacy and name == _WEIGHTS
                else _FILES[name]
            )
            (stage / name).write_bytes(data)
        return str(stage)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", snapshot)
    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert damaged.read_bytes() != _FILES[_WEIGHTS]
    assert hosts.requests == []


def test_locked_publication_error_names_the_mirrors_already_attempted(
    hosts, blocked_hub, fluid, monkeypatch
):
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    def cannot_publish(*_args):
        raise ms.PublishBlocked("A file is in use.")

    monkeypatch.setattr(ms, "_publish_all", cannot_publish)
    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = str(excinfo.value)
    assert "Hugging Face" in message
    assert f"modelscope.cn ({FLUID_HUB_REPO})" in message
    assert f"modelscope.cn ({FLUID_AI_REPO})" in message
    assert f"modelscope.ai ({FLUID_HUB_REPO})" in message
    assert f"modelscope.ai ({FLUID_AI_REPO})" in message
    assert "A file is in use" in message


# --------------------------------------------------------------------------
# Undoing a publication survives a failure of its own: a rename that fails,
# a file held open, or the process killed inside the roll-back or inside the
# repair. Whatever happened, after the next repair the final names never hold
# old and new files of one publication side by side.

# Three files an older install holds and one it lacks (`d.txt`, the smallest,
# so `_publish_all` moves it last). The repair walks `expected` in this order,
# the largest file first: `_publish_all` moves it in last of the replaced
# ones, so a repair that put files back one after the other restored it
# before it reached the new files beside it (the external review's trigger A).
_PUB_NEW = {
    "c.onnx.data": b"new weights " * 16,
    "a.json": b'{"new": 1}',
    "b.onnx": b"new graph bytes",
    "d.txt": b"n",
}
_PUB_OLD = {name: b"old " + data for name, data in _PUB_NEW.items() if name != "d.txt"}
_PUB_EXPECTED = _pinned(_PUB_NEW).files


class _Killed(BaseException):
    """The process died at a rename: no `except OSError` sees it."""


class _Renames:
    """`os.replace` that counts the renames and breaks the ones in `faults`:
    "kill" (`_Killed`, and every later rename raises it too: the roll-back in
    `_publish_all`'s `except BaseException` would otherwise run, which a
    killed process never does), "fail" (one `OSError`) or "held" (the file
    being moved is held open from then on: this rename and every later one
    that touches it fail, as on Windows while a scanner or a runtime holds
    it)."""

    def __init__(self, faults: dict[int, str]) -> None:
        self.faults, self.count, self.held = faults, 0, set()
        self.dead = False
        self.real = os.replace

    def __call__(self, src, dst) -> None:
        self.count += 1
        how = self.faults.get(self.count)
        if self.dead or how == "kill":
            self.dead = True
            raise _Killed
        if how == "held":
            self.held.add(Path(src))
        if how == "fail" or {Path(src), Path(dst)} & self.held:
            raise PermissionError(13, "The file is in use", str(src))
        self.real(src, dst)


def _broken(monkeypatch, action, faults: dict[int, str]):
    """Run `action` with `faults`; returns the renames and what it raised."""
    renames = _Renames(faults)
    raised: BaseException | None = None
    with monkeypatch.context() as patch:
        patch.setattr(ms.os, "replace", renames)
        try:
            action()
        except (_Killed, ms.PublishBlocked) as exc:
            raised = exc
    return renames, raised


def _seed_publication(folder: Path) -> list[tuple[str, Path, Path, int]]:
    """The old install and the verified new files at their `.ms-part` names;
    returns `_publish_all`'s list, smallest first like
    `_download_verified_files`."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for name, data in _PUB_OLD.items():
        (folder / name).write_bytes(data)
    staged = []
    for name, data in sorted(_PUB_NEW.items(), key=lambda item: len(item[1])):
        part = folder / f"{name}{ms._PARTIAL_SUFFIX}"
        part.write_bytes(data)
        staged.append((name, part, folder / name, len(data)))
    return staged


def _repair(folder: Path) -> None:
    ms.restore_interrupted_publication(folder, _PUB_EXPECTED)


def _assert_one_install(folder: Path, where: str) -> dict[str, bytes]:
    """The final names hold the old install exactly, or new files only; no
    set-aside file is left; every new file waits at its final or `.ms-part`
    name, so nothing verified is lost."""
    files = _installed(folder)
    finals = {name: files[name] for name in _PUB_NEW if name in files}
    new_only = all(data == _PUB_NEW[name] for name, data in finals.items())
    assert finals == _PUB_OLD or new_only, (where, files)
    set_aside = [name for name in files if name.endswith(ms._SET_ASIDE_SUFFIX)]
    assert not set_aside, (where, files)
    for name, data in _PUB_NEW.items():
        staged = files.get(f"{name}{ms._PARTIAL_SUFFIX}")
        assert data in (finals.get(name), staged), (where, name, files)
    return files


@pytest.mark.parametrize("how", ["kill", "fail", "held"])
def test_a_repair_cut_short_is_finished_by_the_next_without_mixing(
    monkeypatch, tmp_path, how
):
    """A publication killed at each of its renames, then a repair broken at
    each of its renames, then one more repair: old and new files never stand
    side by side, and a further repair changes nothing (idempotent). A repair
    that put the files back one after the other left an old file beside a new
    one whose set-aside copy the next repair then deleted for good."""
    folder = tmp_path / "model"
    checked = 0
    for crash in itertools.count(1):
        renames, _ = _broken(
            monkeypatch,
            lambda: ms._publish_all(_seed_publication(folder)),
            {crash: "kill"},
        )
        if renames.count < crash:
            break  # the publication has no rename left to kill
        for fault in itertools.count(1):
            if fault > 1:
                _broken(
                    monkeypatch,
                    lambda: ms._publish_all(_seed_publication(folder)),
                    {crash: "kill"},
                )
            renames, _ = _broken(monkeypatch, lambda: _repair(folder), {fault: how})
            if renames.count < fault:
                break  # the repair has no rename left to break
            _repair(folder)
            where = f"publication killed at rename {crash}, repair {how} at {fault}"
            files = _assert_one_install(folder, where)
            _repair(folder)
            assert _installed(folder) == files, where
            checked += 1
    assert checked > 10


@pytest.mark.parametrize("how", ["kill", "fail", "held"])
def test_a_roll_back_cut_short_is_finished_by_the_next_repair(
    monkeypatch, tmp_path, how
):
    """A publication fails at each of its renames because the file is held
    open, and its roll-back breaks at each of its own renames. After the next
    repair the folder is one install, and `PublishBlocked` says that the
    installed files were not changed only when the folder is the old install
    again. The old roll-back went on putting set-aside files back after a new
    file refused to leave, so a held file kept its new copy and its set-aside
    one, and the next repair deleted the set-aside copy beside old files."""
    folder = tmp_path / "model"
    untouched = {
        **_PUB_OLD,
        **{f"{name}{ms._PARTIAL_SUFFIX}": data for name, data in _PUB_NEW.items()},
    }
    checked = 0
    for failed in itertools.count(1):
        renames, _ = _broken(
            monkeypatch,
            lambda: ms._publish_all(_seed_publication(folder)),
            {failed: "held"},
        )
        if renames.count < failed:
            break  # the publication has no rename left to fail
        for fault in itertools.count(failed + 1):
            renames, raised = _broken(
                monkeypatch,
                lambda: ms._publish_all(_seed_publication(folder)),
                {failed: "held", fault: how},
            )
            if renames.count < fault:
                break  # the roll-back has no rename left to break
            where = f"publication held at rename {failed}, roll-back {how} at {fault}"
            if how != "kill":
                assert isinstance(raised, ms.PublishBlocked), where
                unchanged = _installed(folder) == untouched
                text = str(raised)
                assert ("were not changed" in text) == unchanged, (where, text)
                assert unchanged or "incomplete" in text, (where, text)
            _repair(folder)
            _assert_one_install(folder, where)
            checked += 1
    assert checked > 10


# --------------------------------------------------------------------------
# A hub that returns the folder as it is.
#
# huggingface_hub 2.6.0 does not raise when it cannot reach the Hub and the
# folder already holds something: it hands the folder back, and the download
# went on to "downloaded incompletely" without asking any ModelScope host.
# An incomplete folder after the hub returned is treated like a raised error.

_WEIGHTS = "encoder-model.int8.onnx.data"


def _progress_reports() -> tuple[list[tuple[int, int, int]], object]:
    reports: list[tuple[int, int, int]] = []
    return reports, lambda *report: reports.append(report)


def test_kept_partials_alone_are_resumed_from_the_mirror(hosts, blocked_hub, fluid):
    """What a cut ModelScope download leaves: every file a `.ms-part`, the
    small ones whole, the weights a third."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    fluid.mkdir(parents=True)
    kept = len(_FILES[_WEIGHTS]) // 3
    for name, data in _FILES.items():
        partial = fluid / f"{name}{ms._PARTIAL_SUFFIX}"
        partial.write_bytes(data[:kept] if name == _WEIGHTS else data)
    reports, hook = _progress_reports()

    local_webgpu_asr.download_webgpu_model_snapshot(
        FLUID_SPEECH_PRO_MODEL_SIZE, progress_hook=hook
    )

    assert _installed(fluid) == _FILES
    assert [r for _h, n, r in hosts.fetches if n == _WEIGHTS] == [f"bytes={kept}-"]
    total = sum(len(data) for data in _FILES.values())
    assert reports[-1] == (total, total, len(_FILES[_WEIGHTS]) - kept)
    assert {reported_total for _, reported_total, _ in reports} == {total}
    assert [done for done, _, _ in reports] == sorted(done for done, _, _ in reports)


def test_a_second_attempt_after_both_sources_failed_installs(hosts, blocked_hub, fluid):
    """What the first attempt leaves behind decides whether the hub returns
    the folder the second time; huggingface_hub 2.6.0 itself leaves nothing
    in an empty folder when it raises (measured against the real hub)."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    hosts.cut(CN, _WEIGHTS, 5)

    with pytest.raises(RuntimeError):
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)
    hosts.heal()
    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES


def test_hub_returning_an_incomplete_staging_folder_triggers_fallback(
    hosts, fluid, monkeypatch
):
    hosts.host(CN, FLUID_HUB_REPO, _FILES)

    def returned_as_is(_repo_id, **kwargs):
        stage = Path(kwargs["local_dir"])
        stage.mkdir(parents=True)
        (stage / "config.json").write_bytes(_FILES["config.json"])
        return str(stage)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", returned_as_is)
    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert "config.json" not in [name for _host, name, _range in hosts.fetches]


@pytest.mark.parametrize("sizes", ["same", "other"])
def test_an_old_complete_install_stays_usable_after_the_pinned_table_changed(
    hosts, blocked_hub, fluid, sizes
):
    """An install from before the pinned table changed, every required file
    there. The Models tab lists it as downloaded and never queues it, so only
    `scripts/download_model.py` gets here. Returned as it is, it stays the
    old model; replaced, only by the verified pinned copy. Never a mix."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    fluid.mkdir(parents=True)
    old = {
        name: b"OLD-" + (data[4:] if sizes == "same" else data)
        for name, data in _FILES.items()
    }
    for name, data in old.items():
        (fluid / name).write_bytes(data)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert hosts.requests


def test_a_partial_whisper_snapshot_is_completed_from_modelscope_cn(
    hosts, blocked_hub, tmp_path, monkeypatch
):
    """The hub cache layout: a snapshot `refs/main` names, holding only the
    file a cut Hugging Face download finished first."""
    repo_id = config.MODEL_REPO_MAP["large-v3-turbo"]
    root = tmp_path / f"models--{repo_id.replace('/', '--')}"
    snapshot = root / "snapshots" / ("a" * 40)
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").write_bytes(_WHISPER_FILES["config.json"])
    (root / "refs").mkdir()
    (root / "refs" / "main").write_text("a" * 40, encoding="utf-8")
    hosts.host(CN, repo_id, _WHISPER_FILES)
    reports, hook = _progress_reports()

    monkeypatch.setitem(
        config.PINNED_MODEL_FILES, "large-v3-turbo", _pinned(_WHISPER_FILES)
    )
    local_faster_whisper.download_model_snapshot(
        "large-v3-turbo", str(tmp_path), progress_hook=hook
    )

    found = local_faster_whisper.resolve_cached_whisper_snapshot(
        "large-v3-turbo", str(tmp_path)
    )
    assert found is not None
    assert hosts.downloads()
    assert reports[-1][0] == reports[-1][1]


@pytest.mark.parametrize("model_name", [FLUID_SPEECH_PRO_MODEL_SIZE, "large-v3-turbo"])
def test_with_the_mirrors_off_a_returned_folder_is_not_called_downloaded(
    hosts, blocked_hub, fluid, tmp_path, monkeypatch, model_name
):
    """Hugging Face was never reached, so the text must not say a download
    ran and came out incomplete."""
    monkeypatch.setenv("STT_APP_DISABLE_MODELSCOPE", "1")
    if model_name == FLUID_SPEECH_PRO_MODEL_SIZE:
        fluid.mkdir(parents=True)
        (fluid / f"{_WEIGHTS}{ms._PARTIAL_SUFFIX}").write_bytes(b"cut")
    else:
        repo_id = config.MODEL_REPO_MAP[model_name]
        root = tmp_path / f"models--{repo_id.replace('/', '--')}"
        (root / "snapshots" / ("a" * 40)).mkdir(parents=True)
        (root / "snapshots" / ("a" * 40) / "config.json").write_bytes(b"{}")
        (root / "refs").mkdir()
        (root / "refs" / "main").write_text("a" * 40, encoding="utf-8")

    with pytest.raises(RuntimeError) as excinfo:
        local_faster_whisper.download_model_snapshot(model_name, str(tmp_path))

    message = _readable(str(excinfo.value))
    assert "downloaded incompletely" not in message, message
    assert ms.SWITCHED_OFF_TEXT in message, message
    # Every model's text ends with where to read what to do.
    assert message.endswith(f"See {config.DOC_MODELS_PATH}."), message
    assert hosts.requests == []


# --------------------------------------------------------------------------
# A set-aside copy of an earlier publication is never taken for part of a
# later one (final review of round 41, the reviewer's `orphan_probe.py`).

_ORPHAN_V1 = {"a": b"A-v1" * 10, "b": b"B-v1" * 20}
_ORPHAN_DAMAGED_A = b"A-damaged".ljust(40, b"x")


def _orphan_folder(folder: Path) -> None:
    """What two failed deletions leave: publication 1 installed `a` and `b`
    but could not delete `b.ms-old`, nor could the repair at the start of
    the next download. Then `a` was damaged, so the next one replaces it."""
    folder.mkdir(parents=True)
    (folder / "a").write_bytes(_ORPHAN_DAMAGED_A)
    (folder / "b").write_bytes(_ORPHAN_V1["b"])
    (folder / f"b{ms._SET_ASIDE_SUFFIX}").write_bytes(b"B-v0" * 20)


def _publish_orphan_folder(hosts, folder: Path) -> None:
    hosts.host(CN, "org/m", _ORPHAN_V1)
    ms._download_verified_files(
        ms.MirrorCopy(CN, "org/m"), folder, _pinned(_ORPHAN_V1).files
    )


def test_a_set_aside_copy_of_an_earlier_publication_is_never_put_back(
    hosts, monkeypatch, tmp_path
):
    """Publication 2 is killed right after it set `a` aside. The repair
    undoes publication 2, and `b`, which publication 2 never touched, keeps
    its current bytes: the stale `b.ms-old` went before anything moved."""
    folder = tmp_path / "m"
    _orphan_folder(folder)

    real_replace = os.replace
    dead: list[bool] = []

    def killed_after_setting_a_aside(src, dst):
        if dead:
            raise _Killed  # a dead process runs no roll-back
        real_replace(src, dst)
        if Path(dst).name == f"a{ms._SET_ASIDE_SUFFIX}":
            dead.append(True)
            raise _Killed

    monkeypatch.setattr(ms.os, "replace", killed_after_setting_a_aside)
    with pytest.raises(_Killed):
        _publish_orphan_folder(hosts, folder)
    monkeypatch.setattr(ms.os, "replace", real_replace)
    assert _installed(folder).get(f"a{ms._SET_ASIDE_SUFFIX}") == _ORPHAN_DAMAGED_A
    ms.restore_interrupted_publication(folder, _pinned(_ORPHAN_V1).files)

    files = _installed(folder)
    assert files["b"] == _ORPHAN_V1["b"], files
    assert files["a"] == _ORPHAN_DAMAGED_A, files
    assert not [name for name in files if name.endswith(ms._SET_ASIDE_SUFFIX)], files


def test_a_set_aside_copy_that_cannot_be_deleted_blocks_the_publication(
    hosts, monkeypatch, tmp_path
):
    """Then nothing is set aside or moved, and the verified file waits."""
    folder = tmp_path / "m"
    _orphan_folder(folder)
    real_unlink = Path.unlink

    def held(path, missing_ok=False):
        if path.name == f"b{ms._SET_ASIDE_SUFFIX}":
            raise PermissionError(13, "The file is in use", str(path))
        return real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)
    before = _installed(folder)

    with pytest.raises(ms.PublishBlocked) as excinfo:
        _publish_orphan_folder(hosts, folder)

    message = _readable(str(excinfo.value))
    assert f"b{ms._SET_ASIDE_SUFFIX}" in message, message
    assert "were not changed" in message, message
    files = _installed(folder)
    assert {name: files.get(name) for name in before} == before
    assert files[f"a{ms._PARTIAL_SUFFIX}"] == _ORPHAN_V1["a"]


def _staged_for(folder: Path, files: dict[str, bytes], names: tuple[str, ...]):
    for name in names:
        (folder / f"{name}{ms._PARTIAL_SUFFIX}").write_bytes(files[name])
    return [
        (name, folder / f"{name}{ms._PARTIAL_SUFFIX}", folder / name, len(files[name]))
        for name in names
    ]


@pytest.mark.parametrize(
    "full",
    [
        OSError(errno.ENOSPC, "No space left on device"),
        OSError(None, "There is not enough space on the disk", None, 112),
    ],
    ids=["enospc", "winerror-112"],
)
def test_a_full_cache_drive_asks_for_space_not_for_a_closed_program(
    monkeypatch, tmp_path, full
):
    """The final rename failed with a full-disk error: the text names the full
    drive, and does not send the user to close a program that holds the file."""
    folder = tmp_path / "m"
    staged = _seed_publication(folder)
    real = os.replace

    def replace(src, dst):
        if str(src).endswith(ms._PARTIAL_SUFFIX):
            raise full
        real(src, dst)

    monkeypatch.setattr(ms.os, "replace", replace)

    with pytest.raises(ms.PublishBlocked) as excinfo:
        ms._publish_all(staged, [target for *_rest, target, _size in staged])

    message = _readable(str(excinfo.value))
    assert "the cache drive is full" in message, message
    assert "Free some space" in message, message
    assert "close what has the model loaded" not in message, message
    assert "most likely in use" not in message, message


def test_read_only_old_files_leave_no_set_aside_copy_and_block_nothing(tmp_path):
    """Old files with the Windows read-only attribute (`scripts/import_model.py`
    copies with `shutil.copy2`, which keeps it) are set aside by a rename,
    which the attribute allows, but their deletion is refused (WinError 5).
    The attribute is cleared and the copy deleted, so no `.ms-old` file is
    left and the next publication is not blocked by it."""
    folder = tmp_path / "m"
    folder.mkdir()
    old = {"a": b"A0" * 10, "b": b"B0" * 20}
    new = {"a": b"A1" * 10, "b": b"B1" * 20}
    targets = [folder / "a", folder / "b"]
    for name, data in old.items():
        (folder / name).write_bytes(data)
        os.chmod(folder / name, stat.S_IREAD)
    try:
        ms._publish_all(_staged_for(folder, new, ("a", "b")), targets)

        files = _installed(folder)
        assert not [n for n in files if n.endswith(ms._SET_ASIDE_SUFFIX)], files
        assert files == new

        (folder / "a").write_bytes(b"AX" * 10)  # damaged: the next one replaces it
        ms._publish_all(_staged_for(folder, new, ("a",)), targets)

        assert _installed(folder) == new
    finally:
        for path in folder.iterdir():
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


def test_a_block_at_an_empty_name_deletes_no_set_aside_copy(monkeypatch, tmp_path):
    """A publication under one pinned table was killed with `a` replaced
    (`a.ms-old` beside it) and `b` set aside with its name empty; the app was
    updated to another table, and the repair at the next download failed at
    its first rename. That download's publication must not delete `a.ms-old`
    before it blocks at `b`: the next repair then undoes the whole killed
    publication, back to the old folder, never the new `a` beside the old
    `b`."""
    folder = tmp_path / "m"
    folder.mkdir()
    old = {"a": b"A0" * 10, "b": b"B0" * 40}
    killed = {"a": b"A1" * 10, "b": b"B1" * 40}
    current = {"a": b"A2" * 10, "b": b"B2" * 40}
    (folder / f"a{ms._SET_ASIDE_SUFFIX}").write_bytes(old["a"])
    (folder / f"b{ms._SET_ASIDE_SUFFIX}").write_bytes(old["b"])
    (folder / "a").write_bytes(killed["a"])
    (folder / f"b{ms._PARTIAL_SUFFIX}").write_bytes(killed["b"])
    table = _pinned(current).files

    renames, _raised = _broken(
        monkeypatch,
        lambda: ms.restore_interrupted_publication(folder, table),
        {1: "fail"},
    )
    assert renames.count >= 1
    with pytest.raises(ms.PublishBlocked):
        ms._publish_all(
            _staged_for(folder, current, ("a", "b")), [folder / "a", folder / "b"]
        )
    ms.restore_interrupted_publication(folder, table)

    files = _installed(folder)
    assert {name: files.get(name) for name in old} == old, files
    assert not [n for n in files if n.endswith(ms._SET_ASIDE_SUFFIX)], files


# --------------------------------------------------------------------------
# An undo the repair could not finish stops the download before any source
# is asked (final review of round 41, re-read, finding 2): Hugging Face
# writes into the same folder and knows nothing of set-aside copies.

_SMALL = "config.json"


def _killed_publication(folder: Path) -> dict[str, bytes]:
    """An old install whose `config.json` and weights differ from `_FILES`,
    and a publication of `_FILES` killed after it set both aside and moved
    the new `config.json` in. Returns the old install."""
    old = {**_FILES, _SMALL: b'{"model_type": "old"}', _WEIGHTS: b"old " * 64}
    folder.mkdir(parents=True)
    for name, data in _FILES.items():
        if name not in (_SMALL, _WEIGHTS):
            (folder / name).write_bytes(data)
    for name in (_SMALL, _WEIGHTS):
        (folder / f"{name}{ms._SET_ASIDE_SUFFIX}").write_bytes(old[name])
    (folder / _SMALL).write_bytes(_FILES[_SMALL])
    (folder / f"{_WEIGHTS}{ms._PARTIAL_SUFFIX}").write_bytes(_FILES[_WEIGHTS])
    return old


def _weights_cannot_return_once(patch) -> None:
    """The repair's rename that puts the old weights back fails once (a
    scanner holds the file for a moment)."""
    real_replace = os.replace
    failed: list[bool] = []

    def replace(src, dst):
        if not failed and Path(src).name == f"{_WEIGHTS}{ms._SET_ASIDE_SUFFIX}":
            failed.append(True)
            raise PermissionError(13, "The file is in use", str(src))
        return real_replace(src, dst)

    patch.setattr(ms.os, "replace", replace)


def _hub_unreachable(repo_id, **kwargs):
    """huggingface_hub 2.6.0 offline: a non-empty folder as it is."""
    found = _hub_folder_as_it_is(repo_id, kwargs)
    if found is None:
        raise OSError("huggingface.co blocked by the proxy")
    return found


def test_an_unfinished_undo_stops_the_download_before_any_source_is_asked(
    hosts, fluid, monkeypatch
):
    """The repair at the start of download 2 puts `config.json` back but not
    the weights. Download 2 went on to Hugging Face, which wrote the new
    `config.json` and was cut; download 3's repair put the old weights back
    beside it, no set-aside copy was left, and the hub returned the folder:
    the new `config.json` beside the old weights, accepted as installed."""
    old = _killed_publication(fluid)
    hub_calls: list[str] = []

    def cut_after_the_small_file(repo_id, **kwargs):
        hub_calls.append(repo_id)
        (Path(kwargs["local_dir"]) / _SMALL).write_bytes(_FILES[_SMALL])
        raise OSError("connection reset by peer")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", cut_after_the_small_file)
    with monkeypatch.context() as patch:
        _weights_cannot_return_once(patch)
        with pytest.raises(RuntimeError) as excinfo:
            local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)
    asked = (list(hub_calls), list(hosts.requests))
    monkeypatch.setattr(huggingface_hub, "snapshot_download", _hub_unreachable)
    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    files = _installed(fluid)
    assert {name: files.get(name) for name in _FILES} in (old, _FILES), files
    assert not [n for n in files if n.endswith(ms._SET_ASIDE_SUFFIX)], files
    assert asked == ([], []), asked
    message = _readable(str(excinfo.value))
    assert f"'{_WEIGHTS}{ms._SET_ASIDE_SUFFIX}'" in message, message
    assert "could not be put back" in message, message


def test_once_the_old_file_can_return_the_next_download_repairs_and_installs(
    hosts, fluid, monkeypatch
):
    """Liveness: the download the unfinished undo stopped is followed by one
    that finishes the undo, fetches nothing it already verified, and
    installs the pinned model with no set-aside copy left."""
    _killed_publication(fluid)
    hosts.host(CN, FLUID_HUB_REPO, _FILES)

    def blocked(repo_id, **kwargs):  # a returned old install would stay old
        raise OSError("huggingface.co blocked by the proxy")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", blocked)
    with monkeypatch.context() as patch:
        _weights_cannot_return_once(patch)
        with pytest.raises(RuntimeError):
            local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)
    assert hosts.requests == []

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert _WEIGHTS not in [name for _h, name, _r in hosts.fetches]


def test_a_stale_set_aside_copy_beside_its_file_does_not_stop_the_download(
    fluid, monkeypatch
):
    """A finished publication whose set-aside copy could not be deleted (nor
    by the repair now): its file is in place, so nothing is unfinished and
    Hugging Face is asked as usual."""
    fluid.mkdir(parents=True)
    for name, data in _FILES.items():
        (fluid / name).write_bytes(data)
    stale = fluid / f"{_SMALL}{ms._SET_ASIDE_SUFFIX}"
    stale.write_bytes(b'{"model_type": "old"}')
    real_unlink = Path.unlink

    def held(path, missing_ok=False):
        if path == stale:
            raise PermissionError(13, "The file is in use", str(path))
        return real_unlink(path, missing_ok=missing_ok)

    hub_calls: list[str] = []

    def hub(repo_id, **kwargs):
        hub_calls.append(repo_id)
        return kwargs["local_dir"]

    monkeypatch.setattr(Path, "unlink", held)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", hub)
    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert hub_calls == []
    assert stale.exists()
