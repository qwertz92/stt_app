"""A ModelScope copy of a pinned model is installed only when every file is
proven identical to the pinned Hugging Face commit; such a model asks
modelscope.cn first, then modelscope.ai, and an unpinned model asks
modelscope.cn only.

The hosts are faked at `modelscope_mirror._open`, the one function every
ModelScope request goes through, so the listing, the lookup order, the
transfer, the local hashing and the publication all run for real.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import logging
import urllib.error
import urllib.parse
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
    status = 200
    headers: dict[str, str] = {}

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
        self.requests: list[str] = []
        self.ranges: dict[str, str] = {}

    def fail(self, endpoint: str, error: BaseException) -> None:
        """Every request to `endpoint` raises `error` (unreachable, 429...)."""
        self._failing[endpoint] = error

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
            body = self._served[(endpoint, repo_id)].get(name, files[name])
            return _Response(body)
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


@pytest.fixture
def blocked_hub(monkeypatch) -> None:
    def blocked(*_args, **_kwargs):
        raise OSError("huggingface.co blocked by the proxy")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", blocked)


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

    message = str(excinfo.value)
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
    message = str(excinfo.value)
    assert "modelscope.cn" in message and "modelscope.ai" in message
    assert "internet connection" not in message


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
# Unpinned models: modelscope.cn only.
#
# An unpinned model has no hash table, so the only check on a mirror's bytes
# is that host's own listing. Every upstream name (Systran, mobiuslabsgmbh,
# onnx-community, ibm-granite, istupakov, FluidVoice-Labs) was free on
# modelscope.ai on 2026-12-08: whoever registers one there would serve
# weights nothing checks. So such a model never asks modelscope.ai, not even
# when modelscope.cn fails.

_NEMOTRON_FILES = {
    name: f"{name} bytes".encode()
    for name in local_webgpu_asr._MODEL_LAYOUTS[NEMOTRON_MODEL_SIZE].required_files
}
_WHISPER_FILES = {
    "config.json": b"{}",
    "model.bin": b"weights",
    "tokenizer.json": b"{}",
    "vocabulary.json": b"[]",
    "preprocessor_config.json": b"{}",
}

# How modelscope.cn can fail: no copy, rate limit, unreachable, timeout, and a
# broken HTTP answer.
_CN_FAILURES = {
    "missing": None,
    "429": urllib.error.HTTPError(CN, 429, "Too Many Requests", {}, None),
    "unreachable": urllib.error.URLError("proxy refused modelscope.cn"),
    "timeout": TimeoutError("timed out"),
    "bad status line": http.client.BadStatusLine("garbage"),
}


def _download_unpinned(model_name: str, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: tmp_path / "nemotron",
    )
    local_faster_whisper.download_model_snapshot(model_name, str(tmp_path))


@pytest.mark.parametrize("failure", sorted(_CN_FAILURES))
@pytest.mark.parametrize("model_name", [NEMOTRON_MODEL_SIZE, "large-v3-turbo"])
def test_an_unpinned_model_never_asks_modelscope_ai(
    hosts, blocked_hub, monkeypatch, tmp_path, model_name, failure
):
    files = _NEMOTRON_FILES if model_name == NEMOTRON_MODEL_SIZE else _WHISPER_FILES
    hosts.host(AI, config.MODEL_REPO_MAP[model_name], files)
    if _CN_FAILURES[failure] is not None:
        hosts.fail(CN, _CN_FAILURES[failure])

    with pytest.raises(RuntimeError):
        _download_unpinned(model_name, tmp_path, monkeypatch)

    assert "www.modelscope.cn" in hosts.asked_hosts()
    assert "www.modelscope.ai" not in hosts.asked_hosts()


@pytest.mark.parametrize("model_name", [NEMOTRON_MODEL_SIZE, "large-v3-turbo"])
def test_an_unpinned_model_comes_from_modelscope_cn(
    hosts, blocked_hub, monkeypatch, tmp_path, model_name
):
    files = _NEMOTRON_FILES if model_name == NEMOTRON_MODEL_SIZE else _WHISPER_FILES
    hosts.host(CN, config.MODEL_REPO_MAP[model_name], files)
    heard: list[str] = []
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: tmp_path / "nemotron",
    )

    local_faster_whisper.download_model_snapshot(
        model_name, str(tmp_path), mirror_hook=heard.append
    )

    assert heard == ["modelscope.cn"]
    assert hosts.downloads() and all(url.startswith(CN) for url in hosts.downloads())


def test_the_override_endpoint_is_asked_for_an_unpinned_model_too(
    hosts, blocked_hub, monkeypatch, tmp_path
):
    """The override is the user's own choice of host, for every model."""
    mirror = "https://mirror.example"
    monkeypatch.setenv("STT_APP_MODELSCOPE_ENDPOINT", mirror)
    hosts.host(mirror, config.MODEL_REPO_MAP[NEMOTRON_MODEL_SIZE], _NEMOTRON_FILES)

    _download_unpinned(NEMOTRON_MODEL_SIZE, tmp_path, monkeypatch)

    assert hosts.asked_hosts() == {"mirror.example"}


# --------------------------------------------------------------------------
# Pinned models: a host that fails is a miss, and so is a copy that fails.

_WEIGHTS = "encoder-model.int8.onnx.data"


def _altered(data: bytes) -> bytes:
    changed = bytearray(data)
    changed[5] ^= 0x01
    return bytes(changed)


def test_a_copy_that_fails_the_hash_makes_way_for_the_next(hosts, blocked_hub, fluid):
    """modelscope.cn lists the pinned hashes and serves other weights; the
    owner's modelscope.ai copy is good. The first failure must not end the
    download, and nothing the failed copy delivered may be reused: every file
    is fetched again from the copy that is installed."""
    hosts.host(
        CN, FLUID_HUB_REPO, _FILES, served={_WEIGHTS: _altered(_FILES[_WEIGHTS])}
    )
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    from_ai = {url.rsplit("/", 1)[1] for url in hosts.downloads() if url.startswith(AI)}
    assert from_ai == set(_FILES)


def test_when_every_copy_fails_the_error_names_each_one(hosts, blocked_hub, fluid):
    bad = {_WEIGHTS: _altered(_FILES[_WEIGHTS])}
    hosts.host(CN, FLUID_HUB_REPO, _FILES, served=bad)
    hosts.host(AI, FLUID_AI_REPO, _FILES, served=bad)

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = str(excinfo.value)
    for host, repo_id in (
        ("modelscope.cn", FLUID_HUB_REPO),
        ("modelscope.ai", FLUID_AI_REPO),
    ):
        assert f"{host} ({repo_id})" in message, message
    assert message.count(_WEIGHTS) >= 2
    assert not set(_installed(fluid)) & set(_FILES)
    assert not [name for name in _installed(fluid) if name.endswith(".ms-part")]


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

    message = str(excinfo.value)
    assert "modelscope.cn could not be reached" in message, message
    assert "modelscope.ai could not be reached" in message, message
    assert "none holds" not in message


def test_an_unusable_listing_is_not_reported_as_a_missing_copy(
    hosts, blocked_hub, fluid
):
    hosts.host(CN, FLUID_HUB_REPO, _FILES, listed={"config.json": (-1, None)})

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = str(excinfo.value)
    assert f"modelscope.cn ({FLUID_HUB_REPO}) failed" in message, message
    assert "negative size" in message, message
    assert f"modelscope.cn ({FLUID_HUB_REPO}) does not exist" not in message


def test_a_refused_override_endpoint_is_not_reported_as_asked(
    hosts, blocked_hub, fluid, monkeypatch
):
    monkeypatch.setenv("STT_APP_MODELSCOPE_ENDPOINT", "http://mirror.corp.example")

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = str(excinfo.value)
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

    message = str(excinfo.value)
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

    assert not [name for name in _installed(fluid) if name.endswith(".ms-part")]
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


class _CutResponse(_Response):
    """Delivers `keep` bytes and then loses the connection."""

    def __init__(self, data: bytes, keep: int) -> None:
        super().__init__(data[:keep])
        self._total = len(data)

    def read(self, *args):
        chunk = super().read(*args)
        if not chunk:
            raise http.client.IncompleteRead(b"", self._total)
        return chunk


@pytest.mark.parametrize("digest", [True, False], ids=["hashed", "unhashed"])
def test_a_transfer_that_ended_short_leaves_no_partial(monkeypatch, tmp_path, digest):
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
            sha256=_sha256(data) if digest else None,
        )

    assert not (tmp_path / "f.bin.ms-part").exists()


def test_an_interrupted_transfer_is_resumed(monkeypatch, tmp_path):
    """Resume stays for what was merely cut off."""
    data = b"0123456789" * 10
    calls: list[dict] = []

    def fake_open(url, headers=None, timeout=60):
        calls.append(dict(headers or {}))
        if len(calls) == 1:
            return _CutResponse(data, 40)
        response = _Response(data[40:])
        response.status = 206
        response.headers = {"Content-Range": f"bytes 40-{len(data) - 1}/{len(data)}"}
        return response

    monkeypatch.setattr(ms, "_open", fake_open)
    dest = tmp_path / "f.bin"
    digest = _sha256(data)

    with pytest.raises(ms.ModelScopeError):
        ms._download_file("o/r", "master", "f.bin", dest, len(data), sha256=digest)
    assert (tmp_path / "f.bin.ms-part").stat().st_size == 40

    ms._download_file("o/r", "master", "f.bin", dest, len(data), sha256=digest)

    assert dest.read_bytes() == data
    assert calls[1] == {"Range": "bytes=40-"}
